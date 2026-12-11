"""R4-2 (Phase 4 re-audit), widened by Shailesh on 11 Dec 2026: a Super
Admin's session alone never issues a working password.

Six doors issue one: Reset Password, Add a person, Add School, the School
Setup import, New Slips, and Edit's code change before first sign-in. At
each, a Super Admin now types their own code (authenticator or backup), in
the same request. A wrong one counts toward their own lock, as on Reset
Two-Factor. School Admins working in their own school are unchanged.

Why: a Super Admin session left open, or taken, could otherwise reset or
create a School Admin or a teacher and walk into that account -- and a
teacher reads their students' uploaded work.
"""
import pyotp
import pytest

from app.core.security import verify_password
from app.models import AuditLog, School, Student, User
from tests.own_code import own_code
from tests.test_learning import PASSWORD, _login, _make_super_admin, _make_teacher
from tests.test_p4b2_edit_person import _ensure_prefix, _kid, _patch
from tests.test_school_setup import _post, _world, _xlsx

CODE_MISSING = "Enter the 6-digit code from your authenticator app, or one of your backup codes."


def _sa(client, db, sx):
    sa = _make_super_admin(db, sx)
    return sa, {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}


def _school_admin(client, admin):
    return {**_login(client, admin.email), "x-auth-role": "ADMIN"}


def _wrong(db, sa) -> str:
    """A well-formed code from a step far from now: never accepted."""
    stored = db.get(User, sa.id)
    totp = pyotp.TOTP(stored.totp_secret)
    return totp.generate_otp(int(totp.timecode(__import__("datetime").datetime.now())) - 500)


def _failed(db, sa, event) -> int:
    db.rollback()  # the client shares this session; see only what was committed
    return db.query(AuditLog).filter(AuditLog.user_id == sa.id, AuditLog.event_type == event).count()


def _refused(response, status, code, message=None):
    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code
    if message is not None:
        assert detail["message"] == message


# --- the six doors, as a Super Admin -------------------------------------------------------


def _doors(client, db, sx):
    """Each door as a function of the own code (None = not sent), with a
    check that nothing was written. Built fresh per test."""
    school, admin, _course = _world(db, sx)
    prefix = _ensure_prefix(db, school)
    teacher = _make_teacher(db, school, f"{sx.lower()}-t")
    old_teacher_hash = db.get(User, teacher.user_id).password_hash
    kid = _kid(db, school, f"{sx.lower()}-k")
    old_kid_hash = db.get(User, kid.user_id).password_hash

    def body(own, **rest):
        return {**rest, **({"ownCode": own} if own is not None else {})}

    def reset(h, own):
        return client.post(f"/api/roster/people/{teacher.user_id}/reset-password", headers=h, json=body(own))

    def create(h, own):
        return client.post(
            "/api/roster/people",
            headers=h,
            json=body(own, role="TEACHER", fullName="New Teacher", email=f"new-{sx.lower()}@example.com", schoolId=school.id),
        )

    def add_school(h, own):
        return client.post(
            "/api/schools-admin",
            headers=h,
            json=body(own, name=f"Fresh School {sx}", board="CBSE", city="Mysuru", adminFullName="A B",
                      adminEmail=f"fresh-{sx.lower()}@example.com"),
        )

    def import_(h, own):
        form = {"schoolId": school.id, **({"ownCode": own} if own is not None else {})}
        return client.post(
            "/api/roster/setup/import",
            headers=h,
            data=form,
            files={"file": ("setup.xlsx", _xlsx([], [("Imported Child", 5, "B", 1)]),
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )

    def slips(h, own):
        return client.post("/api/roster/sections/slips", headers=h, json=body(own, schoolId=school.id, className="5", section="A"))

    def edit(h, own):
        return _patch(client, h, kid.user_id, **body(own, code=f"{prefix}-0777"))

    def unchanged():
        db.rollback()
        db.expire_all()
        assert db.get(User, teacher.user_id).password_hash == old_teacher_hash, "reset wrote"
        assert db.query(User).filter(User.email == f"new-{sx.lower()}@example.com").count() == 0, "create wrote"
        assert db.query(School).filter(School.name == f"Fresh School {sx}").count() == 0, "add school wrote"
        assert (
            db.query(User).join(Student, Student.user_id == User.id)
            .filter(Student.school_id == school.id, User.full_name == "Imported Child").count() == 0
        ), "import wrote"
        assert db.get(User, kid.user_id).password_hash == old_kid_hash, "slips wrote"
        assert db.get(Student, kid.id).student_code == f"STU-{sx.lower()}-k", "edit wrote"

    doors = {
        "reset": (reset, "roster.password_reset_code_failed"),
        "create": (create, "roster.person_create_code_failed"),
        "add_school": (add_school, "platform.school_create_code_failed"),
        "import": (import_, "roster.setup_import_code_failed"),
        "slips": (slips, "roster.section_slips_code_failed"),
        "edit": (edit, "roster.person_edit_code_failed"),
    }
    return doors, unchanged, admin


DOORS = ["reset", "create", "add_school", "import", "slips", "edit"]


@pytest.mark.parametrize("door", DOORS)
def test_a_super_admin_without_their_own_code_is_refused_and_nothing_is_written(client, db_session, door):
    sx = f"OC1{DOORS.index(door)}"
    sa, headers = _sa(client, db_session, sx.lower())
    doors, unchanged, _admin = _doors(client, db_session, sx)
    call, event = doors[door]

    _refused(call(headers, None), 400, "VALIDATION_ERROR", CODE_MISSING)
    unchanged()

    _refused(call(headers, _wrong(db_session, sa)), 400, "INVALID_CODE")
    assert _failed(db_session, sa, event) == 1, "a wrong code is counted, under this door's name"
    unchanged()


@pytest.mark.parametrize("door", DOORS)
def test_a_super_admin_with_their_own_code_goes_through(client, db_session, door):
    sx = f"OC2{DOORS.index(door)}"
    sa, headers = _sa(client, db_session, sx.lower())
    doors, _unchanged, _admin = _doors(client, db_session, sx)
    call, _event = doors[door]

    done = call(headers, own_code(db_session, sa))
    assert done.status_code in (200, 201), done.text


@pytest.mark.parametrize("door", ["reset", "create", "import", "slips", "edit"])
def test_a_school_admin_in_their_own_school_needs_no_code(client, db_session, door):
    sx = f"OC3{DOORS.index(door)}"
    doors, _unchanged, admin = _doors(client, db_session, sx)
    call, _event = doors[door]
    done = call(_school_admin(client, admin), None)
    assert done.status_code in (200, 201), done.text


@pytest.mark.parametrize("body", [None, {}, {"ownCode": None}])
def test_a_school_admins_reset_works_with_no_body_an_empty_one_or_a_null_code(client, db_session, body):
    sx = f"OC4{[None, {}, {'ownCode': None}].index(body)}"
    _doors_, _unchanged, admin = _doors(client, db_session, sx)
    teacher = _make_teacher(db_session, admin_school(db_session, admin), f"{sx.lower()}-t2")
    headers = _school_admin(client, admin)
    url = f"/api/roster/people/{teacher.user_id}/reset-password"
    done = client.post(url, headers=headers) if body is None else client.post(url, headers=headers, json=body)
    assert done.status_code == 200, done.text


def admin_school(db, admin):
    from app.models import SchoolAdmin

    return db.get(School, db.query(SchoolAdmin).filter(SchoolAdmin.user_id == admin.id).one().school_id)


# --- the code itself: once only, backup codes, the lock ---------------------------------


def test_an_own_code_is_taken_once_and_a_backup_code_works_and_is_spent(client, db_session):
    import json

    from app.core.security import hash_password

    sa, headers = _sa(client, db_session, "oc5")
    school, _admin, _course = _world(db_session, "OC5")
    teachers = [_make_teacher(db_session, school, f"oc5-t{i}") for i in range(3)]

    code = own_code(db_session, sa)
    first = client.post(f"/api/roster/people/{teachers[0].user_id}/reset-password", headers=headers, json={"ownCode": code})
    assert first.status_code == 200, first.text
    again = client.post(f"/api/roster/people/{teachers[1].user_id}/reset-password", headers=headers, json={"ownCode": code})
    _refused(again, 400, "CODE_ALREADY_USED")

    stored = db_session.get(User, sa.id)
    stored.totp_backup_codes_json = json.dumps([hash_password("ABCD-EFGH-JK")])
    db_session.commit()
    backup = client.post(
        f"/api/roster/people/{teachers[1].user_id}/reset-password", headers=headers, json={"ownCode": "ABCD-EFGH-JK"}
    )
    assert backup.status_code == 200, backup.text
    db_session.expire_all()
    assert json.loads(db_session.get(User, sa.id).totp_backup_codes_json) == []
    spent = client.post(
        f"/api/roster/people/{teachers[2].user_id}/reset-password", headers=headers, json={"ownCode": "ABCD-EFGH-JK"}
    )
    _refused(spent, 400, "INVALID_CODE")


def test_five_wrong_own_codes_lock_the_super_admin(client, db_session):
    sa, headers = _sa(client, db_session, "oc6")
    school, _admin, _course = _world(db_session, "OC6")
    teacher = _make_teacher(db_session, school, "oc6-t")
    url = f"/api/roster/people/{teacher.user_id}/reset-password"
    statuses = [client.post(url, headers=headers, json={"ownCode": _wrong(db_session, sa)}).status_code for _ in range(5)]
    assert statuses[:4] == [400] * 4 and statuses[4] == 423
    locked = client.post(url, headers=headers, json={"ownCode": own_code(db_session, sa)})
    assert locked.status_code == 423, "a right code doesn't open a locked account"
    db_session.expire_all()
    assert verify_password(PASSWORD, db_session.get(User, sa.id).password_hash)


# --- nothing pending when the code is checked (advisor, REVIEW 11 Dec) -------------------


@pytest.mark.parametrize("door", DOORS)
def test_nothing_is_pending_in_the_session_when_the_own_code_is_checked(client, db_session, door, monkeypatch):
    """A wrong code is counted by record_failed_attempt, which commits: any
    write still pending at the check would be committed with it. So at
    every door the session must hold nothing new, changed or deleted when
    the code is checked."""
    from app.api import routes_roster

    sx = f"OC6{DOORS.index(door)}"
    sa, headers = _sa(client, db_session, sx.lower())
    doors, _unchanged, _admin = _doors(client, db_session, sx)
    call, _event = doors[door]

    seen = []
    real = routes_roster.verify_own_second_factor

    def watching(db, *args, **kwargs):
        seen.append((list(db.new), [o for o in db.dirty if db.is_modified(o)], list(db.deleted)))
        return real(db, *args, **kwargs)

    monkeypatch.setattr(routes_roster, "verify_own_second_factor", watching)
    done = call(headers, own_code(db_session, sa))
    assert done.status_code in (200, 201), done.text
    assert len(seen) == 1, "the code is checked once"
    assert seen[0] == ([], [], []), f"pending at the check: {seen[0]}"


def test_an_edit_with_a_name_a_roll_and_a_code_and_a_wrong_own_code_changes_nothing(client, db_session):
    sa, headers = _sa(client, db_session, "oc7")
    school, _admin, _course = _world(db_session, "OC7")
    prefix = _ensure_prefix(db_session, school)
    kid = _kid(db_session, school, "oc7-k")
    db_session.commit()
    before = db_session.get(User, kid.user_id)
    old_name, old_roll = before.full_name, db_session.get(Student, kid.id).roll_number

    refused = _patch(
        client, headers, kid.user_id, fullName="Renamed Child", rollNumber="42", code=f"{prefix}-0778", ownCode=_wrong(db_session, sa)
    )
    _refused(refused, 400, "INVALID_CODE")
    db_session.rollback()
    db_session.expire_all()
    assert db_session.get(User, kid.user_id).full_name == old_name
    stored = db_session.get(Student, kid.id)
    assert stored.roll_number == old_roll
    assert stored.student_code == "STU-oc7-k"
