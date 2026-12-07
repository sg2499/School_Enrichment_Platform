"""Batch R3, ship 1 (4 Dec 2026): the Phase 3 re-audit's findings R3-1 (the way
back in), R3-2, R3-3, R3-4, R3-5 (frontend only), R3-6 and R3-7.

See claude/PHASE3_REAUDIT_4DEC.md for each finding.
"""

import importlib
import ipaddress
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.models import AuditLog, User, UserSession
from app.services.auth_service import MAX_FAILED_LOGIN_ATTEMPTS
from tests.test_files_and_paper_access_batch_a import _code, _link, _one_page
from tests.test_learning import (
    PASSWORD,
    _login,
    _make_school,
    _make_school_admin,
    _make_super_admin,
    _make_teacher,
)


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _fail_five_times(client, identifier: str, sign_in_as: str | None = None):
    last = None
    body = {"identifier": identifier, "password": "Wrong-password-1"}
    if sign_in_as:
        body["signInAs"] = sign_in_as
    for _ in range(MAX_FAILED_LOGIN_ATTEMPTS):
        last = client.post("/api/auth/login", json=body)
    return last


def _as_super_admin(client, sa: User) -> dict:
    return {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}


# --- R3-1: a way back in ------------------------------------------------------------------------


def test_r3_1_a_super_admin_unlocks_another_super_admin(client, db_session):
    db = db_session
    locked = _make_super_admin(db, "R31A")
    other = _make_super_admin(db, "R31B")
    assert _fail_five_times(client, locked.email).status_code == 423
    # The owner's own correct password is refused while locked ...
    assert client.post("/api/auth/login", json={"identifier": locked.email, "password": PASSWORD}).status_code == 423

    response = client.post(f"/api/roster/people/{locked.id}/unlock", headers=_as_super_admin(client, other))
    assert response.status_code == 200, response.text
    assert response.json()["wasLocked"] is True
    db.expire_all()
    assert db.get(User, locked.id).locked_until is None
    # ... and accepted once unlocked (the two-factor step follows).
    assert client.post("/api/auth/login", json={"identifier": locked.email, "password": PASSWORD}).status_code == 200
    events = {row.event_type for row in db.query(AuditLog).filter(AuditLog.user_id.in_([locked.id, other.id]))}
    assert {"roster.person_unlocked", "auth.unlocked_by_staff"} <= events


def test_r3_1_a_super_admin_is_otherwise_still_not_managed_from_people(client, db_session):
    db = db_session
    target = _make_super_admin(db, "R31C")
    actor = _make_super_admin(db, "R31D")
    headers = _as_super_admin(client, actor)
    status = client.patch(f"/api/roster/people/{target.id}/status", headers=headers, json={"isActive": False})
    assert status.status_code == 403
    assert status.json()["detail"]["message"] == "Super Admin accounts can't be managed from this page."
    reset = client.post(f"/api/roster/people/{target.id}/reset-password", headers=headers)
    assert reset.status_code == 403
    own = client.post(f"/api/roster/people/{actor.id}/unlock", headers=headers)
    assert own.status_code == 422
    assert own.json()["detail"]["message"] == "You can't unlock your own account here."


def test_new_g6_2_a_school_admin_asking_about_a_super_admin_gets_the_made_up_id_answer(client, db_session):
    db = db_session
    school = _make_school(db, "R31E")
    admin = _make_school_admin(db, school, "R31E")
    sa = _make_super_admin(db, "R31E")
    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    real = client.post(f"/api/roster/people/{sa.id}/unlock", headers=headers)
    made_up = client.post("/api/roster/people/no-such-account/unlock", headers=headers)
    assert real.status_code == made_up.status_code == 404
    strip = lambda r: {k: v for k, v in r.json()["detail"].items() if k != "requestId"}
    assert strip(real) == strip(made_up)


def test_r3_1_the_unlock_script_opens_the_only_super_admin(client, db_session, monkeypatch, capsys):
    """The case nothing on screen covers: the one Super Admin is locked."""
    db = db_session
    only = _make_super_admin(db, "R31F")
    assert _fail_five_times(client, only.email).status_code == 423
    from app import database

    class _Keep:
        def __call__(self):
            return self

        def __getattr__(self, name):
            return getattr(db, name)

        def close(self):
            pass

    monkeypatch.setattr(database, "SessionLocal", _Keep())
    script = importlib.import_module("scripts.unlock_account")

    assert script.main(["--email", only.email]) == 0
    out = capsys.readouterr().out
    assert "is locked for" in out and "READ ONLY" in out
    db.expire_all()
    assert db.get(User, only.id).locked_until is not None

    assert script.main(["--email", only.email, "--by", "nobody@example.com", "--apply", "--yes"]) == 1
    # --apply with no --by: a sentence, not a traceback.
    assert script.main(["--email", only.email, "--apply", "--yes"]) == 1
    assert "--apply needs --by" in capsys.readouterr().out
    db.expire_all()
    assert db.get(User, only.id).locked_until is not None

    # --by may be the locked account itself: whoever runs this holds the database.
    assert script.main(["--email", only.email, "--by", only.email, "--apply", "--yes"]) == 0
    assert "can sign in again now" in capsys.readouterr().out
    db.expire_all()
    assert db.get(User, only.id).locked_until is None
    assert client.post("/api/auth/login", json={"identifier": only.email, "password": PASSWORD}).status_code == 200

    # Not locked, and unknown: said plainly, nothing changed.
    assert script.main(["--email", only.email]) == 0
    assert "is not locked" in capsys.readouterr().out
    assert script.main(["--email", "nobody-at-all@example.com"]) == 1


def test_r3_1_the_unlock_script_prints_no_angle_brackets():
    """PowerShell rejects < in a pasted hint (the Phase 2 lesson)."""
    text = Path(__file__).resolve().parents[1].joinpath("scripts", "unlock_account.py").read_text(encoding="utf-8")
    printed = [line for line in text.splitlines() if "print(" in line]
    assert printed and not any("<" in line for line in printed)


# --- R3-3: every role is told why ---------------------------------------------------------------


def _session_row(db, user_id):
    return db.query(UserSession).filter(UserSession.user_id == user_id).order_by(UserSession.created_at.desc()).first()


@pytest.mark.parametrize(
    ("role", "cap_hours", "sentence"),
    [
        ("STUDENT", 10, "Your session has reached its 10-hour limit, so you have been signed out. Sign in again to carry on."),
        ("ADMIN", 12, "Your session has reached its 12-hour limit, so you have been signed out. Sign in again to carry on."),
        ("SUPER_ADMIN", 12, "Your session has reached its 12-hour limit, so you have been signed out. Sign in again to carry on."),
    ],
)
def test_r3_3_the_session_cap_says_so_in_each_role(client, db_session, role, cap_hours, sentence):
    from tests.test_learning import _make_sectioned_student

    db = db_session
    school = _make_school(db, f"R33{role[:2]}")
    if role == "STUDENT":
        person = _make_sectioned_student(db, school, f"R33{role[:2]}", class_name="5", section="A")
        user = db.get(User, person.user_id)
        headers = {**_login(client, person.student_code), "x-auth-role": "STUDENT"}
    elif role == "ADMIN":
        user = _make_school_admin(db, school, f"R33{role[:2]}")
        headers = {**_login(client, user.email), "x-auth-role": "ADMIN"}
    else:
        user = _make_super_admin(db, f"R33{role[:2]}")
        headers = _as_super_admin(client, user)
    row = _session_row(db, user.id)
    row.created_at = datetime.now(UTC) - timedelta(hours=cap_hours, minutes=1)
    row.last_seen_at = datetime.now(UTC)
    db.commit()
    ended = client.get("/api/auth/me", headers=headers)
    assert ended.status_code == 401
    assert ended.json()["detail"]["message"] == sentence


def test_r3_3_a_device_signed_out_from_the_security_page_says_so(client, db_session):
    db = db_session
    school = _make_school(db, "R33SO")
    admin = _make_school_admin(db, school, "R33SO")
    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    row = _session_row(db, admin.id)
    row.revoked_at = datetime.now(UTC)
    db.commit()
    ended = client.get("/api/auth/me", headers=headers)
    assert ended.status_code == 401
    assert ended.json()["detail"]["message"] == (
        "This device was signed out, from another tab or from your Security page. Sign in again to carry on."
    )


def test_r3_3_a_later_attempt_on_a_locked_admin_gives_the_minutes_left_and_who_can_help(client, db_session):
    db = db_session
    school = _make_school(db, "R33LK")
    admin = _make_school_admin(db, school, "R33LK")
    assert _fail_five_times(client, admin.email).status_code == 423
    stored = db.get(User, admin.id)
    stored.locked_until = datetime.now(UTC) + timedelta(minutes=6, seconds=30)
    db.commit()
    later = client.post("/api/auth/login", json={"identifier": admin.email, "password": PASSWORD})
    assert later.status_code == 423
    assert later.json()["detail"]["message"] == (
        "Too many incorrect sign-in attempts. This account is locked for 7 minutes more. "
        "Try again after that, or ask the Krama Super Admin to unlock it now."
    )


def test_r3_3_a_locked_super_admin_reads_exactly_like_a_locked_admin(client, db_session):
    """The lock sentence reaches whoever typed the email, signed in or not:
    a Super Admin's must not differ from an admin's, or it names them."""
    db = db_session
    sa = _make_super_admin(db, "R33SA")
    admin = _make_school_admin(db, _make_school(db, "R33SB"), "R33SB")
    for_sa = _fail_five_times(client, sa.email)
    for_admin = _fail_five_times(client, admin.email)
    assert for_sa.status_code == for_admin.status_code == 423
    def said(response):
        detail = response.json()["detail"]
        return detail["code"], detail["message"]

    assert said(for_sa) == said(for_admin)
    assert for_sa.json()["detail"]["message"].endswith("or ask the Krama Super Admin to unlock it now.")
    later_sa = client.post("/api/auth/login", json={"identifier": sa.email, "password": PASSWORD})
    later_admin = client.post("/api/auth/login", json={"identifier": admin.email, "password": PASSWORD})
    assert said(later_sa) == said(later_admin)


def test_r3_review_a_deactivated_account_is_marked_as_not_undone_by_signing_in(client, db_session):
    db = db_session
    school = _make_school(db, "R3DA")
    teacher = _make_teacher(db, school, "R3DA")
    headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    db.get(User, teacher.user_id).is_active = False
    db.commit()
    ended = client.get("/api/auth/me", headers=headers)
    assert ended.status_code == 401
    detail = ended.json()["detail"]
    assert detail["code"] == "UNAUTHORIZED"
    assert detail["details"] == {"signInAgain": False}


def test_r3_3_a_sign_in_with_no_record_left_is_not_called_a_sign_out(client, db_session):
    db = db_session
    school = _make_school(db, "R33NR")
    admin = _make_school_admin(db, school, "R33NR")
    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    db.delete(_session_row(db, admin.id))
    db.commit()
    ended = client.get("/api/auth/me", headers=headers)
    assert ended.status_code == 401
    assert ended.json()["detail"]["message"] == (
        "This sign-in is no longer on record, so this page is signed out. Sign in again to carry on."
    )


def test_r3_3_the_settings_screen_does_not_show_an_idle_limit_that_never_applies(client, db_session):
    sa = _make_super_admin(db_session, "R33ST")
    rules = {r["role"]: r for r in client.get("/api/overview/platform", headers=_as_super_admin(client, sa)).json()["signIn"]["rules"]}
    assert rules["ADMIN"]["idle"] == "Not used: the 12-hour limit applies"
    assert rules["SUPER_ADMIN"]["idle"] == "Not used: the 12-hour limit applies"
    assert rules["TEACHER"]["idle"] == "2 hours" and rules["STUDENT"]["idle"] == "30 minutes"


# --- R3-2: bookmarks and link addresses ---------------------------------------------------------


def _with_bookmark(action: bytes) -> bytes:
    return _one_page(
        catalog=b"/Outlines 4 0 R",
        more={
            4: b"<< /Type /Outlines /First 5 0 R /Last 5 0 R /Count 1 >>",
            5: b"<< /Title (Answers) /Parent 4 0 R /A " + action + b" >>",
        },
    )


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a bookmark that runs a script", _with_bookmark(b"<< /S /JavaScript /JS (app.alert(1)) >>")),
        ("a bookmark that launches a program", _with_bookmark(b"<< /S /Launch /F (calc.exe) >>")),
        ("a link to a javascript: address", _link(b"<< /S /URI /URI (javascript:alert(1)) >>")),
        ("a link to a JavaScript: address in odd case with spaces", _link(b"<< /S /URI /URI (  JavaScript:alert(1)) >>")),
        ("a link to a file: address", _link(b"<< /S /URI /URI (file:///C:/Windows/calc.exe) >>")),
        ("a link with no scheme", _link(b"<< /S /URI /URI (www.example.com) >>")),
    ],
)
def test_r3_2_refused(name, data):
    assert _code(data) == "UNSAFE_PDF", name


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a bookmark that jumps to a page", _with_bookmark(b"<< /S /GoTo /D [3 0 R /Fit] >>")),
        ("a bookmark to a web page", _with_bookmark(b"<< /S /URI /URI (https://example.com/notes) >>")),
        ("a link in capitals", _link(b"<< /S /URI /URI (HTTPS://EXAMPLE.COM) >>")),
        ("an email link", _link(b"<< /S /URI /URI (mailto:teacher@example.com) >>")),
    ],
)
def test_r3_2_still_accepted(name, data):
    assert _code(data) is None, name


def test_r3_2_a_looping_bookmark_tree_is_refused_not_walked_for_ever():
    data = _one_page(
        catalog=b"/Outlines 4 0 R",
        more={
            4: b"<< /Type /Outlines /First 5 0 R >>",
            5: b"<< /Title (A) /Next 6 0 R >>",
            6: b"<< /Title (B) /Next 5 0 R >>",
        },
    )
    assert _code(data) == "UNSAFE_PDF"


# --- R3-4: one sentence for a file you may not read -----------------------------------------------


def test_r3_4_another_schools_file_reads_exactly_like_a_made_up_one(client, db_session):
    from tests.test_files_and_paper_access_batch_a import SMALL, _attach_on_paper, _paper, _written_world

    db = db_session
    w = _written_world(db, "R34")
    paper, _teacher = _paper(db, w, SMALL)
    (student,) = w["students"]
    attachment_id = _attach_on_paper(db, paper, student, submit=True).id
    other_school = _make_school(db, "R34B")
    other_admin = _make_school_admin(db, other_school, "R34B")
    headers = {**_login(client, other_admin.email), "x-auth-role": "ADMIN"}
    real = client.get(f"/api/attachments/{attachment_id}", headers=headers)
    made_up = client.get("/api/attachments/no-such-file", headers=headers)
    assert real.status_code == made_up.status_code == 404
    strip = lambda r: {k: v for k, v in r.json()["detail"].items() if k != "requestId"}
    assert strip(real) == strip(made_up)


# --- R3-6: an IPv6 caller is counted by its /64 ------------------------------------------------


def test_r3_6_addresses_in_one_ipv6_network_share_a_key():
    from app.core.rate_limit import UNIDENTIFIED_CLIENT_KEY, address_key

    a = address_key("2001:db8:1:2::1")
    b = address_key("2001:db8:1:2:ffff:ffff:ffff:fffe")
    assert a == b == "2001:db8:1:2::/64"
    assert address_key("2001:db8:1:3::1") != a
    assert address_key("::ffff:203.0.113.9") == "203.0.113.9"
    assert address_key("203.0.113.9") == "203.0.113.9"
    assert address_key(None) == address_key("not an address") == UNIDENTIFIED_CLIENT_KEY
    assert isinstance(ipaddress.ip_network(a), ipaddress.IPv6Network)


def test_r3_6_the_sign_in_limit_counts_an_ipv6_network_once(client, db_session, monkeypatch):
    """120 a minute from one /64, however many addresses it picks."""
    from app.core import rate_limit

    monkeypatch.setattr(rate_limit, "IS_PRODUCTION", True)
    statuses = []
    for n in range(121):
        response = client.post(
            "/api/auth/login",
            json={"identifier": f"nobody{n}@example.com", "password": "x"},
            headers={"cf-connecting-ip": f"2001:db8:9:9::{n + 1:x}"},
        )
        statuses.append(response.status_code)
    assert statuses[:120] == [401] * 120
    assert statuses[120] == 429


# --- R3-7: no savepoints left ---------------------------------------------------------------------


def test_r3_7_no_savepoint_is_left_in_the_app():
    """On SQLite a savepoint opened before any write commits when released,
    so a later rollback can't undo it; CI runs SQLite only."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    offenders = [str(p) for p in app_dir.rglob("*.py") if "begin_nested(" in p.read_text(encoding="utf-8")]
    assert offenders == []


def test_r3_7_an_import_whose_first_teacher_is_already_on_krama_still_imports_nothing(client, db_session, monkeypatch):
    """The ordering the re-audit reproduced: an existing teacher's first new
    section is written, the second was given away after the check. On SQLite
    the savepoint used to keep the first after "nothing was imported"."""
    from app.models.teacher_assignment import TeacherSectionAssignment
    from app.services import school_setup_service as setup
    from tests.test_learning import _assign_teacher_section
    from tests.test_school_setup import _post, _world, _xlsx

    db = db_session
    school, admin, course = _world(db, "R37")
    existing = _make_teacher(db, school, "R37-existing")
    holder = _make_teacher(db, school, "R37-holder")
    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    workbook = _xlsx([("Teacher R37-existing", existing.user.email, "", "", "5A, 5B", "")], [])
    real_make_plan = setup.make_plan

    def plan_then_lose_5b(db_, school_, *args, **kwargs):
        plan = real_make_plan(db_, school_, *args, **kwargs)
        if kwargs.get("final"):
            _assign_teacher_section(db_, holder, course.id, "B")
        return plan

    monkeypatch.setattr(setup, "make_plan", plan_then_lose_5b)
    response = _post(client, headers, "setup/import", workbook)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "SECTION_ALREADY_ASSIGNED"
    db.expire_all()
    assert db.query(TeacherSectionAssignment).filter(TeacherSectionAssignment.teacher_id == existing.id).count() == 0
