"""Phase 3 Batch A (3 Dec 2026): uploaded files (A-009, A-024) and who reads a
mock paper (A-008). PHASE3_SPEC_1DEC.md sections 4 and 5; his decisions D7, D8
and D10 (claude/PHASE3_DECISIONS_D8_D20_3DEC.md).

A-009: a child's PDF goes when its answer goes (deleting a paper, removing a
test school's people), the bytes as well as the record; files already left
behind are swept by scripts/remove_orphan_files.py; a student's and a
school's uploads stay within their limits; the Super Admin's Reports show
each school's total.

A-024: a PDF is judged by its parsed structure, not by searching its bytes:
anything but a page jump or a web link is refused, wherever in the file it
sits; a file merely mentioning a word is accepted; an upload declaring more
than the limit is turned away before it is read.

A-008: one rule for reading a mock paper, everywhere: the teacher who made
it, the teacher of the section when it was made, and the section's teacher
now. A teacher who has left a section never sees a paper made after they
went; changing and marking stay with the section's teacher now.
"""
import importlib
import json
import struct
import sys
import uuid
import zlib
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.models import AnswerAttachment, AuditLog, ClassLevel, Question, StoredFile, TeacherSectionAssignment
from app.models.papers import MockPaper, QuestionPattern
from app.services import attachment_service, mock_paper_service, mock_results_service, teacher_assignment_service
from app.services import mock_sitting_service as sit
from app.services.practice_access_service import resolve_viewer
from tests.test_answer_attachments import _pdf, _setup, _signed_in
from tests.test_learning import _make_school_admin, _make_super_admin, _make_teacher
from tests.test_mock_papers import NOW, _world
from tests.test_mock_sittings import SMALL, T0, T1, WRITTEN, _paper
from tests.test_practice_tracker import _CH, _target

_CH["BTA1"] = 151
_CH["BTA2"] = 152
_CH["BTA3"] = 153
_CH["BTA4"] = 154
_CH["BTA5"] = 155

MB = 1024 * 1024


# --- PDFs built by hand, so each case is exactly what it claims -----------------------------


def _raw_pdf(objects: dict[int, bytes]) -> bytes:
    out = bytearray(b"%PDF-1.7\n")
    offsets = {}
    for number in sorted(objects):
        offsets[number] = len(out)
        out += f"{number} 0 obj\n".encode() + objects[number] + b"\nendobj\n"
    size = max(objects) + 1
    xref = len(out)
    out += f"xref\n0 {size}\n".encode() + b"0000000000 65535 f \n"
    for number in range(1, size):
        out += (f"{offsets[number]:010d} 00000 n \n" if number in offsets else "0000000000 65535 f \n").encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _one_page(page=b"", catalog=b"", more=None) -> bytes:
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R " + catalog + b">>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] " + page + b">>",
    }
    objects.update(more or {})
    return _raw_pdf(objects)


def _link(action: bytes) -> bytes:
    return _one_page(page=b"/Annots [4 0 R]", more={4: b"<< /Type /Annot /Subtype /Link /Rect [0 0 50 50] /A " + action + b" >>"})


def _script_in_an_object_stream() -> bytes:
    """A PDF 1.5 file whose catalog, and the script it opens with, sit inside
    a compressed object stream: no tell-tale word appears in the raw bytes."""
    inner = {
        2: b"<< /Type /Catalog /Pages 3 0 R /OpenAction 4 0 R >>",
        3: b"<< /Type /Pages /Kids [5 0 R] /Count 1 >>",
        4: b"<< /S /JavaScript /JS (app.alert(1)) >>",
        5: b"<< /Type /Page /Parent 3 0 R /MediaBox [0 0 200 200] >>",
    }
    body, header = b"", []
    for number, data in inner.items():
        header.append(f"{number} {len(body)}")
        body += data + b" "
    head = (" ".join(header) + " ").encode()
    packed = zlib.compress(head + body)
    out = bytearray(b"%PDF-1.7\n")
    stream_at = len(out)
    out += (f"1 0 obj\n<< /Type /ObjStm /N {len(inner)} /First {len(head)} /Filter /FlateDecode /Length {len(packed)} >>\n"
            "stream\n").encode() + packed + b"\nendstream\nendobj\n"
    xref_at = len(out)
    rows = [(0, 0, 65535), (1, stream_at, 0)] + [(2, 1, i) for i in range(len(inner))] + [(1, xref_at, 0)]
    table = b"".join(struct.pack(">BIH", *row) for row in rows)
    out += (f"6 0 obj\n<< /Type /XRef /Size 7 /W [1 4 2] /Root 2 0 R /Length {len(table)} >>\nstream\n").encode()
    out += table + b"\nendstream\nendobj\n" + f"startxref\n{xref_at}\n%%EOF\n".encode()
    return bytes(out)


def _code(data: bytes) -> str | None:
    try:
        attachment_service.check_pdf(data)
    except HTTPException as exc:
        return exc.detail["code"]
    return None


# --- A-024 -----------------------------------------------------------------------------------


def test_a_script_inside_a_compressed_object_stream_is_refused():
    data = _script_in_an_object_stream()
    assert b"JavaScript" not in data and b"OpenAction" not in data  # nothing for a byte search to find
    assert _code(data) == "UNSAFE_PDF"


def test_an_escaped_name_cannot_hide_a_script():
    data = _link(b"<< /S /J#61vaScript /J#53 (app.alert(1)) >>")
    assert b"/JavaScript" not in data and b"/JS " not in data
    assert _code(data) == "UNSAFE_PDF"


@pytest.mark.parametrize(
    "name,data",
    [
        ("a page action off the allow-list", _one_page(page=b"/AA << /O << /S /Hide /T (x) >> >>")),
        ("a link that submits a form", _link(b"<< /S /SubmitForm /F (https://example.com/collect) >>")),
        ("a link that imports data", _link(b"<< /S /ImportData /F (x.fdf) >>")),
        ("an annotation the walk can't read", _one_page(page=b"/Annots 7")),
        ("a file attachment annotation", _one_page(page=b"/Annots [4 0 R]", more={4: b"<< /Type /Annot /Subtype /FileAttachment /Rect [0 0 9 9] >>"})),
        ("a sound annotation", _one_page(page=b"/Annots [4 0 R]", more={4: b"<< /Type /Annot /Subtype /Sound /Rect [0 0 9 9] >>"})),
        ("an XFA form", _one_page(catalog=b"/AcroForm << /Fields [] /XFA 4 0 R >>", more={4: b"<< /Length 0 >>\nstream\n\nendstream"})),
        ("a script after a page jump", _one_page(catalog=b"/OpenAction << /S /GoTo /D [3 0 R /Fit] /Next << /S /JavaScript /JS (x) >> >>")),
        ("a document-level script", _one_page(catalog=b"/Names << /JavaScript 4 0 R >>", more={4: b"<< /Names [(a) 5 0 R] >>", 5: b"<< /S /JavaScript /JS (x) >>"})),
        ("an embedded file", _one_page(catalog=b"/Names << /EmbeddedFiles << /Names [] >> >>")),
        ("a launch link", _link(b"<< /S /Launch /F (calc.exe) >>")),
        ("an annotation type behind a reference", _one_page(page=b"/Annots [4 0 R]", more={4: b"<< /Type /Annot /Subtype 5 0 R /Rect [0 0 9 9] >>", 5: b"/FileAttachment"})),
        ("an action type behind a reference", _one_page(page=b"/Annots [4 0 R]", more={4: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A << /S 5 0 R /JS (x) >> >>", 5: b"/JavaScript"})),
        ("a web address opened unasked", _one_page(catalog=b"/OpenAction << /S /URI /URI (https://example.com) >>")),
        ("a web address on showing a page", _one_page(page=b"/AA << /O << /S /URI /URI (https://example.com) >> >>")),
        ("a fillable form", _one_page(catalog=b"/AcroForm << /Fields [4 0 R] >>", more={4: b"<< /FT /Tx /T (name) /AA << /K << /S /JavaScript /JS (x) >> >> >>"})),
    ],
)
def test_actions_off_the_allow_list_are_refused(name, data):
    assert _code(data) == "UNSAFE_PDF", name


def test_a_chain_of_actions_that_fans_out_is_refused_quickly():
    """An action whose /Next names itself three times is a tree of 3^20
    actions if walked by depth alone; the walk counts every action instead."""
    import time

    data = _one_page(page=b"/Annots [4 0 R]", more={
        4: b"<< /Type /Annot /Subtype /Link /Rect [0 0 9 9] /A 5 0 R >>",
        5: b"<< /S /GoTo /D [3 0 R /Fit] /Next [5 0 R 5 0 R 5 0 R] >>",
    })
    started = time.monotonic()
    assert _code(data) == "UNSAFE_PDF"
    assert time.monotonic() - started < 2


def test_harmless_words_page_jumps_and_web_links_are_accepted():
    words = b"BT (Notes: /JS and /Launch and /JavaScript are only words here) Tj ET"
    mentions = _one_page(page=b"/Contents 4 0 R", more={4: b"<< /Length %d >>\nstream\n" % len(words) + words + b"\nendstream"})
    assert _code(mentions) is None
    assert _code(_one_page(catalog=b"/OpenAction [3 0 R /Fit]")) is None  # open at the first page
    assert _code(_link(b"<< /S /URI /URI (https://example.com) >>")) is None
    assert _code(_link(b"<< /S /GoTo /D [3 0 R /Fit] /Next << /S /URI /URI (https://example.com) >> >>")) is None
    assert _code(_pdf(3)) is None


def test_the_per_file_limit_is_ten_megabytes_and_says_so():
    assert attachment_service.MAX_BYTES == 10 * MB
    assert _code(b"%PDF-1.4\n" + b"0" * (10 * MB + 1)) == "FILE_TOO_LARGE"
    assert attachment_service.TOO_BIG == "That file is too big. A PDF can be up to 10 MB."


@pytest.mark.parametrize("path", [
    "/api/learning/attempts/x/answers/y/attachment",
    "/api/my-papers/x/answers/y/attachment",
])
def test_an_oversized_upload_is_turned_away_before_it_is_read(path):
    """Signed out on purpose: a 413 rather than a sign-in refusal shows the
    gate answered before the route, its sign-in check or its rate limit."""
    browser = TestClient(app)
    too_big = browser.put(path, content=b"0" * (attachment_service.MAX_BYTES + MB + 1),
                          headers={"content-type": "application/pdf"})
    assert too_big.status_code == 413
    assert too_big.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"
    assert too_big.json()["detail"]["message"] == attachment_service.TOO_BIG
    small = browser.put(path, content=b"0" * 100, headers={"content-type": "application/pdf"})
    assert small.status_code != 413


# --- A-009: the delete paths -----------------------------------------------------------------


def _written_world(db, sx, students=1):
    w = _world(db, sx, students=students)
    for p in db.query(QuestionPattern).filter(QuestionPattern.board_course_id == w["chapter"].board_course_id,
                                              QuestionPattern.marks == 3):
        spec = json.loads(p.spec_json)
        keep = {k: spec[k] for k in ("code", "chapter", "skill", "difficulty", "competency") if k in spec}
        p.spec_json, p.question_type = json.dumps({**keep, **WRITTEN}), "Constructed Response"
    db.commit()
    return w


def _attach_on_paper(db, paper, student, *, submit=False):
    view = sit.start(db, student, paper.id, now=T1)
    writing = T1 + timedelta(minutes=6)
    (part,) = view["sections"][1]["places"][0]["halves"][0]["parts"]
    db.get(Question, part["id"]).stem = "Draw a rectangle 4 cm by 3 cm and mark its diagonals."
    db.commit()
    answer, question = sit.answer_for_upload(db, student, paper.id, part["id"], now=writing)
    record = attachment_service._store(db, student, student.user, question, _pdf(1), "rect.pdf", 1, mock_answer_id=answer.id)
    db.commit()
    if submit:
        sit.submit(db, student, paper.id, now=writing + timedelta(minutes=1))
        db.commit()
    return record


def test_deleting_a_paper_takes_its_childrens_files(db_session):
    db = db_session
    w = _written_world(db, "BTA6")
    paper, _teacher = _paper(db, w, SMALL)
    (student,) = w["students"]
    record = _attach_on_paper(db, paper, student, submit=True)
    key, record_id = record.storage_key, record.id
    assert db.get(StoredFile, key) is not None

    admin = resolve_viewer(db, _make_school_admin(db, w["school"], "bta6"))
    size = record.size_bytes
    summary = mock_paper_service.delete_paper(db, admin, paper.id, "Given to the wrong section.", "Practice")
    db.commit()
    db.expire_all()
    assert db.get(StoredFile, key) is None
    assert db.get(AnswerAttachment, record_id) is None
    assert (summary.get("files"), summary.get("fileBytes")) == (1, size)  # for the audit row


def _practice_upload(db, world):
    student_c, student_h = _signed_in(world.student.user.email)
    target = _target(db, world.assignment, world.student)
    attempt = student_c.post("/api/learning/attempts", json={"assignmentTargetId": target.id}, headers=student_h).json()
    return attempt["id"]


def test_removing_a_test_schools_people_takes_their_files(client, db_session):
    db = db_session
    world = _setup(db, "BTA1", "bta1")
    attempt_id = _practice_upload(db, world)
    record = attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, world.q2.id, "a.pdf", _pdf(1))
    key = record.storage_key
    world.school.is_test = True
    db.commit()

    script = importlib.import_module("scripts.remove_unused_people")
    counts = script.remove_people(db, world.school, [], [(world.student, world.student.user)], even_if_used=True)
    db.commit()
    db.expire_all()
    assert db.get(StoredFile, key) is None
    assert db.query(AnswerAttachment).filter(AnswerAttachment.storage_key == key).count() == 0
    assert counts.get("files") == 1
    row = db.query(AuditLog).filter(AuditLog.event_type == "school.unused_people_removed").order_by(AuditLog.created_at.desc()).first()
    assert json.loads(row.event_data_json)["files"] == 1


def test_replacing_a_file_still_leaves_exactly_one(client, db_session):
    db = db_session
    world = _setup(db, "BTA2", "bta2")
    attempt_id = _practice_upload(db, world)
    first = attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, world.q2.id, "a.pdf", _pdf(1))
    first_key = first.storage_key
    second = attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, world.q2.id, "b.pdf", _pdf(2))
    keys = {k for (k,) in db.query(StoredFile.key).filter(StoredFile.key.like(f"answers/{world.student.id}/%"))}
    assert keys == {second.storage_key} and first_key not in keys


# --- A-009: the limits -----------------------------------------------------------------------


def test_a_student_past_their_limit_is_refused_and_nothing_is_saved(client, db_session, monkeypatch):
    db = db_session
    world = _setup(db, "BTA3", "bta3")
    attempt_id = _practice_upload(db, world)
    one = _pdf(1)
    monkeypatch.setattr(attachment_service, "STUDENT_BUDGET_BYTES", 2 * len(one) - 1, raising=False)
    attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, world.q2.id, "a.pdf", one)
    # Replacing a file with one of the same size never grows the total: allowed.
    attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, world.q2.id, "b.pdf", one)
    with pytest.raises(HTTPException) as full:
        attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, world.q3.id, "c.pdf", one)
    db.rollback()
    assert full.value.status_code == 422
    assert full.value.detail["code"] == "UPLOAD_SPACE_FULL"
    assert full.value.detail["message"] == attachment_service.STUDENT_SPACE_FULL
    mine = db.query(AnswerAttachment).filter(AnswerAttachment.student_id == world.student.id).all()
    assert len(mine) == 1
    assert db.query(StoredFile).filter(StoredFile.key.like(f"answers/{world.student.id}/%")).count() == 1


def test_a_school_past_its_limit_is_refused(client, db_session, monkeypatch):
    db = db_session
    world = _setup(db, "BTA4", "bta4")
    attempt_id = _practice_upload(db, world)
    one = _pdf(1)
    attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, world.q2.id, "a.pdf", one)
    from sqlalchemy import func

    from app.models import Student

    used = (db.query(func.sum(AnswerAttachment.size_bytes)).join(Student, Student.id == AnswerAttachment.student_id)
            .filter(Student.school_id == world.school.id).scalar())
    monkeypatch.setattr(attachment_service, "SCHOOL_BUDGET_BYTES", used + len(one) - 1, raising=False)
    with pytest.raises(HTTPException) as full:
        attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, world.q3.id, "c.pdf", one)
    db.rollback()
    assert full.value.detail["code"] == "UPLOAD_SPACE_FULL"
    assert full.value.detail["message"] == attachment_service.SCHOOL_SPACE_FULL
    assert db.query(AnswerAttachment).filter(AnswerAttachment.student_id == world.student.id).count() == 1


def test_the_limits_are_settings_with_his_d7_figures():
    assert (attachment_service.STUDENT_BUDGET_BYTES, attachment_service.SCHOOL_BUDGET_BYTES) == (50 * MB, 500 * MB)


def test_the_reports_show_each_schools_uploaded_work(client, db_session):
    db = db_session
    world = _setup(db, "BTA5", "bta5")
    attempt_id = _practice_upload(db, world)
    for question, pages in ((world.q2, 1), (world.q3, 2)):
        attachment_service.attach_to_attempt(db, world.student, world.student.user, attempt_id, question.id, "a.pdf", _pdf(pages))
    expected = sum(a.size_bytes for a in db.query(AnswerAttachment).filter(AnswerAttachment.student_id == world.student.id))
    super_admin = _make_super_admin(db, "bta5")
    db.commit()
    browser, headers = _signed_in(super_admin.email, "SUPER_ADMIN")
    usage = browser.get("/api/overview/usage", headers=headers).json()
    row = next(s for s in usage["schools"] if s["id"] == world.school.id)
    assert row["storedBytes"] == expected > 0
    assert row["storageLimitBytes"] == 500 * MB
    assert usage["totals"]["storedBytes"] == sum(s["storedBytes"] for s in usage["schools"])


# --- A-009: the sweep ------------------------------------------------------------------------


def test_the_sweep_lists_then_removes_only_old_unnamed_answer_files(client, db_session, monkeypatch, capsys):
    db = db_session
    w = _written_world(db, "BTA8")
    paper, _teacher = _paper(db, w, SMALL)
    live = _attach_on_paper(db, paper, w["students"][0])
    tag = uuid.uuid4().hex[:8]
    old = datetime.now(UTC) - timedelta(hours=2)
    orphans = [f"answers/sweep-{tag}/{n}.pdf" for n in (1, 2)]
    young = f"answers/sweep-{tag}/young.pdf"
    other = f"logos/sweep-{tag}.png"
    for key in orphans:
        db.add(StoredFile(key=key, data=b"x" * 100, created_at=old))
    db.add(StoredFile(key=young, data=b"y" * 10, created_at=datetime.now(UTC)))
    db.add(StoredFile(key=other, data=b"z" * 10, created_at=old))
    db.commit()

    script = importlib.import_module("scripts.remove_orphan_files")
    found, newer = script.find_orphans(db)
    found_keys = {k for k, _c, _s in found}
    assert set(orphans) <= found_keys
    assert {young, other, live.storage_key}.isdisjoint(found_keys)
    assert newer >= 1
    assert {k: s for k, _c, s in found if k in orphans} == {orphans[0]: 100, orphans[1]: 100}

    # The read-only run, and --apply without an active Super Admin: nothing goes.
    from app import database

    class _Keep:
        def __call__(self):
            return self

        def __getattr__(self, name):
            return getattr(db, name)

        def close(self):
            pass

    monkeypatch.setattr(database, "SessionLocal", _Keep())
    monkeypatch.setattr(sys, "argv", ["remove_orphan_files"])
    assert script.main() == 0
    assert "READ ONLY" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["remove_orphan_files", "--by", "nobody@example.com", "--apply"])
    assert script.main() == 1
    assert all(db.get(StoredFile, key) is not None for key in orphans)

    # --apply with an active Super Admin and a typed YES: the old unnamed
    # answer files go, and nothing else.
    operator = _make_super_admin(db, "bta-sweep")
    db.commit()
    monkeypatch.setattr(sys, "argv", ["remove_orphan_files", "--by", operator.email, "--apply"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": "YES")
    assert script.main() == 0
    assert "Done: removed" in capsys.readouterr().out
    db.expire_all()
    assert all(db.get(StoredFile, key) is None for key in orphans)
    for kept in (young, other, live.storage_key):
        assert db.get(StoredFile, kept) is not None
    row = db.query(AuditLog).filter(AuditLog.event_type == "platform.orphan_files_removed").order_by(AuditLog.created_at.desc()).first()
    details = json.loads(row.event_data_json)
    assert row.user_id == operator.id and details["files"] >= 2 and details["via"] == "remove_orphan_files.py"

    # The removal itself takes only unnamed files, whatever it is handed.
    assert script.remove_orphans(db, [live.storage_key], operator_id=None) == (0, 0)
    db.rollback()
    assert db.get(StoredFile, live.storage_key) is not None
    db.query(StoredFile).filter(StoredFile.key.in_([young, other])).delete(synchronize_session=False)
    db.commit()


# --- A-008: one rule for reading a mock paper ------------------------------------------------


def _refused(call, status=404):
    with pytest.raises(HTTPException) as err:
        call()
    assert err.value.status_code == status, err.value.detail
    return err.value.detail


def _visible(db, viewer, school_id):
    """What the list shows and what the results roll-ups read, for one school."""
    listed = {p["id"] for p in mock_paper_service.list_papers(db, viewer)}
    rolled = {pid for (pid,) in db.query(MockPaper.id).filter(MockPaper.school_id == school_id,
                                                               mock_results_service.readable_papers_clause(viewer))}
    return listed, rolled


def _handed_over(db, sx):
    """5A's teacher R hands the section to N, who starts yesterday. R made
    `earlier` ten days ago, while teaching 5A; N made `later` after R left,
    and a child has handed it in with a PDF attached."""
    w = _written_world(db, sx)
    school = w["school"]
    (student,) = w["students"]
    former = w["teacher"]                                      # R: taught 5A from 1 Apr
    # #277: "teaches it now" reaches back to the start of the school year, so
    # the school's year is set here, around today, to keep `earlier` inside
    # it whatever the date the suite runs on.
    from app.models import AcademicYear

    db.add(AcademicYear(school_id=school.id, label=f"T{sx}", start_date=date.today() - timedelta(days=60),
                        end_date=date.today() + timedelta(days=300), is_current=True))
    earlier, _r = _paper(db, w, SMALL)
    db.get(MockPaper, earlier.id).created_at = datetime.now(UTC) - timedelta(days=10)
    db.commit()
    yesterday = date.today() - timedelta(days=1)
    held = db.query(TeacherSectionAssignment).filter_by(teacher_id=former.id, section="A", end_date=None).one()
    held.end_date = yesterday
    db.commit()
    newcomer = _make_teacher(db, school, f"{sx.lower()}-n")
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").first()
    teacher_assignment_service.assign_teacher_to_section(
        db, school_id=school.id, teacher_id=newcomer.id, class_level_id=level.id, section="A",
        board_course_id=w["chapter"].board_course_id, start_date=yesterday, admin_user_id=None,
    )
    db.commit()
    n = resolve_viewer(db, newcomer.user)
    scope = mock_paper_service.analytics_service.parse_scope(w["scope"])
    later = mock_paper_service.create_draft(
        db, n, scope, title="After R Left", raw_format=SMALL, format_id=None, chapter_ids=[w["chapter"].id],
        opens_at=T0, closes_at=T0 + timedelta(hours=3),
    )
    mock_paper_service.approve(db, n, later.id, now=NOW)
    db.commit()
    record = _attach_on_paper(db, later, student, submit=True)
    return {"school": school, "student": student, "former": former, "newcomer": newcomer,
            "r": resolve_viewer(db, former.user), "n": n, "earlier": earlier, "later": later, "record": record}


def test_a_teacher_who_has_left_a_section_never_reads_a_paper_made_after(client, db_session):
    db = db_session
    h = _handed_over(db, "BTA9")
    r, earlier, later, student = h["r"], h["earlier"], h["later"], h["student"]

    # R: every page of the later paper, and its file, as if it didn't exist.
    for call in (
        lambda: mock_paper_service.detail(db, r, later.id),
        lambda: sit.results(db, r, later.id),
        lambda: sit.marking(db, r, later.id),
        lambda: sit.review_place(db, r, later.id, student.id, "any"),
        lambda: sit.save_marks(db, r, later.id, []),
    ):
        assert _refused(call)["message"] == "That mock paper couldn't be found."
    db.rollback()
    browser, headers = _signed_in(h["former"].user.email)
    assert browser.get(f"/api/attachments/{h['record'].id}", headers=headers).status_code == 404
    listed, rolled = _visible(db, r, h["school"].id)
    assert later.id not in listed and later.id not in rolled

    # (guard) R still reads the paper made while R taught, and changes nothing.
    assert mock_paper_service.detail(db, r, earlier.id)["id"] == earlier.id
    assert earlier.id in listed and earlier.id in rolled
    _refused(lambda: mock_paper_service.update_draft(db, r, earlier.id, title="Renamed"), 403)
    _refused(lambda: sit.save_marks(db, r, earlier.id, []), 403)
    db.rollback()


def test_the_sections_teacher_now_reads_earlier_papers_and_every_view_agrees(client, db_session):
    db = db_session
    h = _handed_over(db, "BTA10")
    n, r, earlier, later, school = h["n"], h["r"], h["earlier"], h["later"], h["school"]

    # The roll-ups (Tracker, Class Analytics) now count the earlier paper for
    # N, as the paper's own pages always let N open it (D10, Option B).
    listed_n, rolled_n = _visible(db, n, school.id)
    assert {earlier.id, later.id} <= rolled_n

    # (guard) N reads and marks both, and opens the child's file.
    assert mock_paper_service.detail(db, n, earlier.id)["id"] == earlier.id
    sit.marking(db, n, earlier.id)
    sit.marking(db, n, later.id)
    db.commit()
    browser, headers = _signed_in(h["newcomer"].user.email)
    assert browser.get(f"/api/attachments/{h['record'].id}", headers=headers).status_code == 200

    # The list and the roll-ups agree for each of them; (guard) the admin sees all.
    admin = resolve_viewer(db, _make_school_admin(db, school, "bta10"))
    db.commit()
    listed_r, rolled_r = _visible(db, r, school.id)
    listed_a, rolled_a = _visible(db, admin, school.id)
    assert {earlier.id, later.id} <= listed_a
    assert (listed_r, listed_n, listed_a) == (rolled_r, rolled_n, rolled_a)
