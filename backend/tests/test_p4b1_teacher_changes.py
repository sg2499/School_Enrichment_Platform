"""Phase 4 Batch 1 (7 Dec 2026): changing a section's teacher from School
Setup (#276), India dates for every teacher-assignment check (#278), and the
sections list that feeds the screen and its Teachers tile (#279).

Reuses test_teacher_assignments.py's helpers: a CBSE school, Class 5, 2FA
pre-enrolled admins, unique suffixes because the test database is shared.
"""
import os
import threading
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import literal

from app.models import Board, BoardCourse, ClassLevel, School, TeacherSectionAssignment
from app.services import teacher_assignment_service as tas
from tests.test_teacher_assignments import (
    _get_or_create_board_course,
    _login,
    _make_school,
    _make_school_admin,
    _make_teacher,
)

START = "2026-04-01"


def _today() -> date:
    return datetime.now(tas.IST).date()


def _world(db, suffix: str, teachers: int = 2):
    school = _make_school(db, f"p4b1{suffix}")
    people = [_make_teacher(db, school, f"p4b1{suffix}{n}") for n in range(teachers)]
    course, level = _get_or_create_board_course(db, f"p4b1{suffix}")
    admin = _make_school_admin(db, school, f"p4b1{suffix}")
    return school, people, course, level, admin


def _assign(client, headers, teacher, level, course, section="A", start=START):
    return client.post(
        "/api/teacher-assignments",
        json={"teacherId": teacher.id, "classLevelId": level.id, "section": section,
              "boardCourseId": course.id, "startDate": start},
        headers=headers,
    )


def _open_rows(db, school):
    db.expire_all()
    return (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.school_id == school.id, TeacherSectionAssignment.end_date.is_(None))
        .all()
    )


# --- #278: India dates ------------------------------------------------------------------------


class _AtOneInTheMorningIST(datetime):
    """01:00 IST on 8 Dec 2026, which is still 7 Dec in UTC."""

    FIXED = datetime(2026, 12, 7, 19, 30, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.FIXED.astimezone(tz) if tz else cls.FIXED.replace(tzinfo=None)


def test_a_transfer_dated_today_in_india_is_accepted_between_midnight_and_half_past_five(
    client, db_session, monkeypatch
):
    school, (a, b), course, level, admin = _world(db_session, "d1")
    headers = _login(client, admin.email)
    first = _assign(client, headers, a, level, course)
    assert first.status_code == 200, first.text
    monkeypatch.setattr(tas, "datetime", _AtOneInTheMorningIST)
    response = client.post(
        f"/api/teacher-assignments/{first.json()['id']}/transfer",
        json={"newTeacherId": b.id, "transferDate": "2026-12-08"},
        headers=headers,
    )
    assert response.status_code == 200, response.text


def test_the_incoming_teacher_reads_work_set_at_one_in_the_morning_on_their_first_day(db_session):
    """Start dates are India dates; a record made at 01:00 IST on the first
    day is the incoming teacher's, in both the Python rule and its SQL twin."""
    school, (a, b), course, level, _admin = _world(db_session, "d2")
    db_session.add_all([
        TeacherSectionAssignment(school_id=school.id, teacher_id=a.id, class_level_id=level.id, section="A",
                                 board_course_id=course.id, start_date=date(2026, 4, 1), end_date=date(2026, 12, 8)),
        TeacherSectionAssignment(school_id=school.id, teacher_id=b.id, class_level_id=level.id, section="A",
                                 board_course_id=course.id, start_date=date(2026, 12, 8)),
    ])
    db_session.commit()
    made = datetime(2026, 12, 7, 19, 30, tzinfo=UTC)  # 01:00 IST, 8 Dec
    rule = {"class_level_id": level.id, "section": "A", "board_course_id": course.id, "record_created_at": made}
    assert tas.teacher_may_read_record(db_session, teacher_id=b.id, **rule) is True
    assert tas.teacher_may_read_record(db_session, teacher_id=a.id, **rule) is False

    def sql_reads(teacher_id):
        clause = tas.readable_record_window_clause(
            teacher_id=teacher_id, class_level_id_col=literal(level.id), section_col=literal("A"),
            board_course_id_col=literal(course.id), created_at_col=literal(made),
        )
        return db_session.query(literal(1)).filter(clause).first() is not None

    assert sql_reads(b.id) is True
    assert sql_reads(a.id) is False


def test_an_assignment_cannot_start_in_the_future(client, db_session):
    school, (a, _b), course, level, admin = _world(db_session, "d3")
    headers = _login(client, admin.email)
    response = _assign(client, headers, a, level, course, start=(_today() + timedelta(days=1)).isoformat())
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "INVALID_START_DATE"


def test_an_assignment_cannot_start_before_the_previous_teacher_finished(client, db_session):
    school, (a, b), course, level, admin = _world(db_session, "d4")
    headers = _login(client, admin.email)
    first = _assign(client, headers, a, level, course)
    ended = client.post(f"/api/teacher-assignments/{first.json()['id']}/end", json={"endDate": "2026-06-01"}, headers=headers)
    assert ended.status_code == 200, ended.text
    early = _assign(client, headers, b, level, course, start="2026-05-15")
    assert early.status_code == 422
    assert early.json()["detail"]["message"].startswith("This class's previous teacher taught it until 1 Jun 2026")
    body = client.get("/api/roster/sections", headers=headers).json()
    [section] = [s for s in body["sections"] if s["className"] == "5" and s["section"] == "A"]
    [free] = [m for m in section["subjectsWithoutTeacher"] if m["boardCourseId"] == course.id]
    assert free["earliestStart"] == "2026-06-01"
    assert _assign(client, headers, b, level, course, start="2026-06-01").status_code == 200


# --- assign: the subject must belong to the class and the school's board ----------------------


def test_assign_refuses_another_boards_subject_and_another_classs_subject(client, db_session):
    school, (a, _b), course, level, admin = _world(db_session, "c1")
    headers = _login(client, admin.email)
    cisce = db_session.query(Board).filter(Board.code == "CISCE").first()
    if not cisce:
        cisce = Board(code="CISCE", display_name="ICSE")
        db_session.add(cisce)
        db_session.flush()
    other_board = BoardCourse(board_id=cisce.id, class_level_id=level.id, code="MATH-p4b1c1-I",
                              display_name="Mathematics", status="PUBLISHED")
    seven = db_session.query(ClassLevel).filter(ClassLevel.code == "7").first()
    if not seven:
        seven = ClassLevel(code="7", display_name="Class 7", display_order=7)
        db_session.add(seven)
        db_session.flush()
    other_class = BoardCourse(board_id=course.board_id, class_level_id=seven.id, code="MATH-p4b1c1-7",
                              display_name="Mathematics", status="PUBLISHED")
    db_session.add_all([other_board, other_class])
    db_session.commit()
    for wrong in (other_board, other_class):
        response = _assign(client, headers, a, level, wrong)
        assert response.status_code == 404, response.text
        assert response.json()["detail"]["message"] == "That subject couldn't be found for this board and class."
    assert _open_rows(db_session, school) == []


# --- #276: end without a successor ------------------------------------------------------------


def test_end_without_a_successor_leaves_the_section_with_no_teacher(client, db_session):
    school, (a, _b), course, level, admin = _world(db_session, "e1")
    headers = _login(client, admin.email)
    first = _assign(client, headers, a, level, course).json()
    response = client.post(f"/api/teacher-assignments/{first['id']}/end", json={"endDate": _today().isoformat()}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["endDate"] == _today().isoformat()
    assert _open_rows(db_session, school) == []
    again = client.post(f"/api/teacher-assignments/{first['id']}/end", json={"endDate": _today().isoformat()}, headers=headers)
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "ASSIGNMENT_ALREADY_ENDED"


def test_end_refuses_a_date_before_the_start_or_in_the_future(client, db_session):
    school, (a, _b), course, level, admin = _world(db_session, "e2")
    headers = _login(client, admin.email)
    first = _assign(client, headers, a, level, course).json()
    for bad in ("2026-03-31", (_today() + timedelta(days=1)).isoformat()):
        response = client.post(f"/api/teacher-assignments/{first['id']}/end", json={"endDate": bad}, headers=headers)
        assert response.status_code == 422, bad
        assert response.json()["detail"]["code"] == "INVALID_END_DATE"
    assert len(_open_rows(db_session, school)) == 1


def test_end_of_another_schools_class_reads_like_a_made_up_id(client, db_session):
    school, (a, _b), course, level, _admin = _world(db_session, "e3")
    other, _people, _c, _l, other_admin = _world(db_session, "e3x", teachers=0)
    own_headers = _login(client, _make_school_admin(db_session, school, "p4b1e3own").email)
    row = _assign(client, own_headers, a, level, course).json()
    client.post("/api/auth/logout", headers=own_headers)
    headers = _login(client, other_admin.email)
    theirs = client.post(f"/api/teacher-assignments/{row['id']}/end", json={"endDate": _today().isoformat()}, headers=headers)
    made_up = client.post("/api/teacher-assignments/no-such-id/end", json={"endDate": _today().isoformat()}, headers=headers)
    assert theirs.status_code == made_up.status_code == 404
    assert theirs.json()["detail"]["message"] == made_up.json()["detail"]["message"]
    assert len(_open_rows(db_session, school)) == 1


def test_a_teacher_cannot_end_or_move_classes(client, db_session):
    school, (a, b), course, level, admin = _world(db_session, "e4")
    headers = _login(client, admin.email)
    row = _assign(client, headers, a, level, course).json()
    client.post("/api/auth/logout", headers=headers)
    teacher_headers = _login(client, a.user.email)
    assert client.post(f"/api/teacher-assignments/{row['id']}/end", json={"endDate": _today().isoformat()},
                       headers=teacher_headers).status_code == 403
    assert client.post("/api/teacher-assignments/transfer-many",
                       json={"assignmentIds": [row["id"]], "newTeacherId": b.id, "transferDate": _today().isoformat()},
                       headers=teacher_headers).status_code == 403


# --- #276: several classes at once ------------------------------------------------------------


def test_several_classes_move_to_one_teacher_together(client, db_session):
    school, (a, b), course, level, admin = _world(db_session, "m1")
    headers = _login(client, admin.email)
    ids = [_assign(client, headers, a, level, course, section=s).json()["id"] for s in ("A", "B", "C")]
    response = client.post("/api/teacher-assignments/transfer-many",
                           json={"assignmentIds": ids, "newTeacherId": b.id, "transferDate": _today().isoformat()},
                           headers=headers)
    assert response.status_code == 200, response.text
    assert len(response.json()["moved"]) == 3
    assert sorted(r.teacher_id for r in _open_rows(db_session, school)) == [b.id] * 3


def test_if_one_class_has_changed_none_of_them_move(client, db_session):
    school, (a, b, c), course, level, admin = _world(db_session, "m2", teachers=3)
    headers = _login(client, admin.email)
    ids = [_assign(client, headers, a, level, course, section=s).json()["id"] for s in ("A", "B", "C")]
    moved_meanwhile = client.post(f"/api/teacher-assignments/{ids[1]}/transfer",
                                  json={"newTeacherId": c.id, "transferDate": _today().isoformat()}, headers=headers)
    assert moved_meanwhile.status_code == 200
    response = client.post("/api/teacher-assignments/transfer-many",
                           json={"assignmentIds": ids, "newTeacherId": b.id, "transferDate": _today().isoformat()},
                           headers=headers)
    assert response.status_code == 409
    assert response.json()["detail"]["message"] == tas.STALE_MESSAGE
    holders = {r.section: r.teacher_id for r in _open_rows(db_session, school)}
    assert holders == {"A": a.id, "B": c.id, "C": a.id}


def test_another_schools_class_in_the_list_moves_nothing(client, db_session):
    school, (a, b), course, level, admin = _world(db_session, "m3")
    other, (x,), _c, _l, other_admin = _world(db_session, "m3x", teachers=1)
    other_headers = _login(client, other_admin.email)
    theirs = _assign(client, other_headers, x, level, course).json()["id"]
    client.post("/api/auth/logout", headers=other_headers)
    headers = _login(client, admin.email)
    mine = _assign(client, headers, a, level, course).json()["id"]
    response = client.post("/api/teacher-assignments/transfer-many",
                           json={"assignmentIds": [mine, theirs], "newTeacherId": b.id, "transferDate": _today().isoformat()},
                           headers=headers)
    assert response.status_code == 409
    assert [r.teacher_id for r in _open_rows(db_session, school)] == [a.id]
    assert [r.teacher_id for r in _open_rows(db_session, other)] == [x.id]


def test_a_wrong_pick_can_be_undone_the_same_day(client, db_session):
    """A to B, back to A, then to B again, all on one day: one open row at
    every step, and the teacher whose window was empty reads nothing."""
    school, (a, b), course, level, admin = _world(db_session, "u1")
    headers = _login(client, admin.email)
    row = _assign(client, headers, a, level, course).json()["id"]
    today = _today().isoformat()
    for to in (b, a):
        moved = client.post(f"/api/teacher-assignments/{row}/transfer",
                            json={"newTeacherId": to.id, "transferDate": today}, headers=headers)
        assert moved.status_code == 200, moved.text
        row = moved.json()["newAssignment"]["id"]
        assert len(_open_rows(db_session, school)) == 1
    made_now = datetime.now(UTC)
    rule = {"class_level_id": level.id, "section": "A", "board_course_id": course.id, "record_created_at": made_now}
    assert tas.teacher_may_read_record(db_session, teacher_id=b.id, **rule) is False
    assert tas.teacher_may_read_record(db_session, teacher_id=a.id, **rule) is True
    last = client.post(f"/api/teacher-assignments/{row}/transfer",
                       json={"newTeacherId": b.id, "transferDate": today}, headers=headers)
    assert last.status_code == 200
    assert [r.teacher_id for r in _open_rows(db_session, school)] == [b.id]


# --- what is waiting, and the sections list ---------------------------------------------------


def test_waiting_counts_for_the_change_dialog(client, db_session):
    school, (a, _b), course, level, admin = _world(db_session, "w1")
    headers = _login(client, admin.email)
    row = _assign(client, headers, a, level, course).json()
    response = client.get("/api/teacher-assignments/waiting", params={"ids": [row["id"]]}, headers=headers)
    assert response.status_code == 200, response.text
    [entry] = response.json()["classes"]
    # withoutTeacher: NEW-P4-4, earlier work in the class on Unassigned Marking.
    assert entry == {"assignmentId": row["id"], "label": "5A Mathematics", "teacherName": a.user.full_name,
                     "waitingPractice": 0, "waitingPapers": 0, "withoutTeacher": 0}
    assert client.get("/api/teacher-assignments/waiting", params={"ids": ["no-such-id"]},
                      headers=headers).status_code == 404


def test_the_sections_list_carries_what_the_change_screen_needs(client, db_session):
    school, (a, b), course, level, admin = _world(db_session, "s1")
    second = BoardCourse(board_id=course.board_id, class_level_id=level.id, code="SCI-p4b1s1",
                         display_name="Science p4b1s1", status="DRAFT")
    db_session.add(second)
    db_session.commit()
    headers = _login(client, admin.email)
    row = _assign(client, headers, a, level, course).json()
    body = client.get("/api/roster/sections", headers=headers).json()
    assert body["boardSet"] is True
    assert body["activeTeachers"] == 2
    assert {t["id"] for t in body["teachers"]} == {a.id, b.id}
    [section] = [s for s in body["sections"] if s["className"] == "5" and s["section"] == "A"]
    [taught] = section["teachers"]
    assert taught["assignmentId"] == row["id"]
    assert taught["teacherId"] == a.id
    assert taught["startDate"] == START
    assert taught["classLevelId"] == level.id and taught["boardCourseId"] == course.id
    missing = {m["boardCourseId"] for m in section["subjectsWithoutTeacher"]}
    assert second.id in missing and course.id not in missing


def test_a_school_with_no_board_is_offered_no_subjects(client, db_session):
    school, (a, _b), course, level, admin = _world(db_session, "s2")
    headers = _login(client, admin.email)
    _assign(client, headers, a, level, course)
    db_session.get(School, school.id).board = None
    db_session.commit()
    body = client.get("/api/roster/sections", headers=headers).json()
    assert body["boardSet"] is False
    assert all(s["subjectsWithoutTeacher"] == [] for s in body["sections"])


# --- guards -----------------------------------------------------------------------------------


def test_a_plain_transfer_still_works_as_before(client, db_session):
    school, (a, b), course, level, admin = _world(db_session, "g1")
    headers = _login(client, admin.email)
    row = _assign(client, headers, a, level, course).json()["id"]
    response = client.post(f"/api/teacher-assignments/{row}/transfer",
                           json={"newTeacherId": b.id, "transferDate": "2026-06-01"}, headers=headers)
    assert response.status_code == 200
    assert response.json()["endedAssignment"]["endDate"] == "2026-06-01"
    assert response.json()["newAssignment"]["startDate"] == "2026-06-01"


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="a race needs a real database; SQLite serialises writes",
)
def test_moving_several_and_moving_one_at_the_same_moment_leave_one_teacher(db_session):
    from fastapi import HTTPException

    from tests.conftest import TestingSessionLocal

    school, (a, b, c), course, level, _admin = _world(db_session, "r1", teachers=3)
    row = TeacherSectionAssignment(school_id=school.id, teacher_id=a.id, class_level_id=level.id, section="A",
                                   board_course_id=course.id, start_date=date(2026, 4, 1))
    db_session.add(row)
    db_session.commit()
    row_id, school_id, today = row.id, school.id, _today()
    barrier, errors, refused = threading.Barrier(2), [], []

    def move_many():
        db = TestingSessionLocal()
        try:
            barrier.wait()
            tas.transfer_many(db, school_id=school_id, assignment_ids=[row_id], new_teacher_id=b.id,
                              transfer_date=today, admin_user_id=None)
            db.commit()
        except HTTPException as exc:
            refused.append(exc.status_code)
            db.rollback()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            db.close()

    def move_one():
        db = TestingSessionLocal()
        try:
            assignment = db.get(TeacherSectionAssignment, row_id)
            barrier.wait()
            tas.transfer_teacher(db, assignment=assignment, new_teacher_id=c.id, transfer_date=today, admin_user_id=None)
            db.commit()
        except HTTPException as exc:
            refused.append(exc.status_code)
            db.rollback()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            db.close()

    threads = [threading.Thread(target=move_many), threading.Thread(target=move_one)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert refused == [409]
    assert len(_open_rows(db_session, school)) == 1


def test_a_mock_paper_made_at_one_in_the_morning_belongs_to_the_incoming_teacher(client, db_session):
    """The same India-date rule on a real timestamp column (MockPaper.created_at,
    timestamptz on Postgres), not a bound value: a paper made at 01:00 IST on
    the incoming teacher's first day is in their window and out of the
    outgoing teacher's; one made at 23:59 IST the evening before is the reverse."""
    from app.models.papers import MockPaper
    from tests.test_files_and_paper_access_batch_a import _handed_over

    db = db_session
    h = _handed_over(db, "P4B1MP")
    first_day = (
        db.query(TeacherSectionAssignment)
        .filter_by(teacher_id=h["newcomer"].id, end_date=None)
        .one()
        .start_date
    )
    paper = db.get(MockPaper, h["earlier"].id)

    def readers(moment):
        paper.created_at = moment.astimezone(UTC)
        db.commit()
        out = set()
        for who in ("former", "newcomer"):
            clause = tas.readable_record_window_clause(
                teacher_id=h[who].id, class_level_id_col=MockPaper.class_level_id, section_col=MockPaper.section,
                board_course_id_col=MockPaper.board_course_id, created_at_col=MockPaper.created_at,
            )
            if db.query(MockPaper.id).filter(MockPaper.id == paper.id, clause).first():
                out.add(who)
        return out

    one_am = datetime(first_day.year, first_day.month, first_day.day, 1, 0, tzinfo=tas.IST)
    assert readers(one_am) == {"newcomer"}
    assert readers(one_am - timedelta(hours=1, minutes=1)) == {"former"}


def test_a_class_set_to_start_later_can_be_ended_and_given_to_someone_from_today(client, db_session):
    """A row made before Phase 4 can start after today. Ending it ends it on
    its own start (it never began), and that empty window holds no one back:
    a new teacher can start today, and the screen says so."""
    school, (a, b), course, level, admin = _world(db_session, "f1")
    later = _today() + timedelta(days=5)
    row = TeacherSectionAssignment(school_id=school.id, teacher_id=a.id, class_level_id=level.id, section="A",
                                   board_course_id=course.id, start_date=later)
    db_session.add(row)
    db_session.commit()
    headers = _login(client, admin.email)
    ended = client.post(f"/api/teacher-assignments/{row.id}/end", json={"endDate": _today().isoformat()}, headers=headers)
    assert ended.status_code == 200, ended.text
    assert ended.json()["endDate"] == later.isoformat()
    body = client.get("/api/roster/sections", headers=headers).json()
    [section] = [s for s in body["sections"] if s["className"] == "5" and s["section"] == "A"]
    [free] = [m for m in section["subjectsWithoutTeacher"] if m["boardCourseId"] == course.id]
    assert free["earliestStart"] is None
    assert _assign(client, headers, b, level, course, start=_today().isoformat()).status_code == 200


def test_a_deactivated_teachers_not_yet_begun_class_holds_no_one_back(client, db_session):
    school, (a, b), course, level, admin = _world(db_session, "f2")
    later = _today() + timedelta(days=5)
    row = TeacherSectionAssignment(school_id=school.id, teacher_id=a.id, class_level_id=level.id, section="A",
                                   board_course_id=course.id, start_date=later)
    db_session.add(row)
    db_session.commit()
    tas.end_assignments_for_teacher(db_session, teacher=a, assignment_ids={row.id})
    db_session.commit()
    headers = _login(client, admin.email)
    assert _assign(client, headers, b, level, course, start=_today().isoformat()).status_code == 200
