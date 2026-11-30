"""A-037 (30 Nov 2026): create_super_admin.py only creates a new account, and
records it.

Before: an email that already had an account was PROMOTED to SUPER_ADMIN. The
role is read from the database on every request, so a school admin's open
session -- already past two-factor -- returned platform-wide Super Admin data
the moment the role changed (proven in a sandbox test on SQLite and Postgres,
403 -> 200 on the same cookies). The account kept its school profile, and the
password the script asked for was silently discarded. Nothing was audited.

His decision, 30 Nov: remove promotion. A school's account and the platform
operator's stay apart.
"""
import json

import pytest

from app.models import AuditLog, SchoolAdmin, Teacher, User
from tests import test_learning as tl
from tests.test_publish_courses_script import _run, script_db  # noqa: F401  (fixture)

STRONG = "Krama-Operator-Key-2026!"
EVENT = "auth.super_admin.created"


def _prompts(monkeypatch, *, password=STRONG, forbid=False):
    """Stub the script's password prompts. With forbid, any prompt fails the
    test: a run that cannot use a password must not ask for one."""
    import getpass

    def ask(_prompt=""):
        if forbid:
            raise AssertionError("the script asked for a password it could not use")
        return password
    monkeypatch.setattr(getpass, "getpass", ask)


def _created_rows(db, email):
    rows = [json.loads(r.event_data_json) for r in db.query(AuditLog).filter_by(event_type=EVENT).all()]
    return [r for r in rows if r["email"] == email]


def test_a_new_super_admin_is_created_and_recorded_in_the_same_commit(script_db, monkeypatch):  # noqa: F811
    db = script_db
    _prompts(monkeypatch)
    email = "operator-a037@example.com"
    assert _run("create_super_admin", ["--email", email, "--full-name", "Platform Operator", "--yes"], monkeypatch) == 0
    db.expire_all()
    user = db.query(User).filter_by(email=email).one()
    assert user.role == "SUPER_ADMIN"
    [row] = _created_rows(db, email)
    assert row == {"superAdminId": user.id, "email": email, "fullName": "Platform Operator",
                   "via": "create_super_admin.py"}
    assert STRONG not in json.dumps(row), "no password in the record"


@pytest.mark.parametrize("role", ["ADMIN", "TEACHER", "STUDENT", "SUPER_ADMIN"])
def test_an_email_that_already_has_an_account_is_refused_and_nothing_changes(script_db, monkeypatch, capsys, role):  # noqa: F811
    db = script_db
    suffix = f"a037-{role.lower()}"
    school = tl._make_school(db, suffix)
    if role == "ADMIN":
        user = tl._make_school_admin(db, school, suffix)
    elif role == "TEACHER":
        user = tl._make_teacher(db, school, suffix).user
    elif role == "STUDENT":
        user = db.get(User, tl._make_sectioned_student(db, school, suffix, class_name="5", section="A").user_id)
    else:
        user = tl._make_super_admin(db, suffix)
    db.commit()
    before = (user.role, user.password_hash, user.session_invalidated_at)
    _prompts(monkeypatch, forbid=True)
    capsys.readouterr()

    assert _run("create_super_admin", ["--email", user.email, "--full-name", "Anyone", "--yes"], monkeypatch) == 1
    out = capsys.readouterr().out
    db.expire_all()
    after = db.get(User, user.id)
    assert (after.role, after.password_hash, after.session_invalidated_at) == before, "nothing about it changes"
    assert f"{user.email} already has an account ({role}). Nothing was changed." in out
    assert "never promoted" in out
    assert _created_rows(db, user.email) == []
    if role == "ADMIN":
        assert db.query(SchoolAdmin).filter_by(user_id=user.id).count() == 1, "its school profile stays its own"
    if role == "TEACHER":
        assert db.query(Teacher).filter_by(user_id=user.id).count() == 1


def test_a_weak_or_mismatched_password_still_creates_nothing(script_db, monkeypatch):  # noqa: F811
    db = script_db
    email = "operator-weak-a037@example.com"
    _prompts(monkeypatch, password="short")
    assert _run("create_super_admin", ["--email", email, "--full-name", "Weak", "--yes"], monkeypatch) == 1
    db.expire_all()
    assert db.query(User).filter_by(email=email).count() == 0
    assert _created_rows(db, email) == []


def test_the_script_has_no_promotion_left_in_it():
    """A guard against it coming back: the only role the script ever writes is
    on a User it has just constructed."""
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "scripts" / "create_super_admin.py").read_text(encoding="utf-8")
    # Reading an existing account's role (to say what it is) is fine;
    # assigning one is what promotion was.
    assert "existing.role =" not in source and ".role = \"SUPER_ADMIN\"" not in source
    assert "Promote" not in source


def test_an_existing_email_stored_with_capitals_is_still_refused(script_db, monkeypatch, capsys):  # noqa: F811
    """Every writer lowercases emails today, but sign-in compares them
    lowercased anyway (auth_service), so an older row may carry capitals. The
    refusal matches the same way, or a second account with the same address in
    another case could be made beside it."""
    db = script_db
    school = tl._make_school(db, "a037-caps")
    admin = tl._make_school_admin(db, school, "a037-caps")
    db.get(User, admin.id).email = "Head.Teacher@Example.com"
    db.commit()
    _prompts(monkeypatch, forbid=True)
    assert _run("create_super_admin", ["--email", "head.teacher@example.com", "--full-name", "X", "--yes"],
                monkeypatch) == 1
    db.expire_all()
    assert db.get(User, admin.id).role == "ADMIN"
    assert db.query(User).filter(User.email.in_(["head.teacher@example.com", "Head.Teacher@Example.com"])).count() == 1
