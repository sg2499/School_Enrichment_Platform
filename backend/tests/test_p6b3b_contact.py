"""Phase 6 Batch 3b (#290, 18 Dec 2026): a teacher's email and mobile corrected.

PATCH /api/roster/people/{id} takes `email` and `mobile` for a teacher: ""
clears one, leaving it out keeps it. They are checked by the setup
workbook's rules and sentences. One taken by anyone else on Krama gets the
workbook's sentence, whoever holds it, and a rejection row with no address.
A real change ends every sign-in of the teacher, and the admin's trail holds
the old and new values masked. Saving the same value again changes nothing.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.core.cookies import SESSION_COOKIE_NAMES
from app.core.security import decode_token
from app.main import app
from app.models import AuditLog, User, UserSession
from app.services.school_setup_service import EMAIL_NOT_ACCEPTED, MOBILE_NOT_ACCEPTED
from tests.test_learning import PASSWORD, _login, _make_school_admin, _make_super_admin, _make_teacher
from tests.test_p4b2_edit_person import _kid
from tests.test_school_setup import _world

ALL_DEVICES = "You've been signed out of all devices. Please sign in again."
BY_SCHOOL_ADMIN = (
    "Your school admin changed the email or mobile you sign in with, so you've been signed out. "
    "Sign in again with your teacher code or your new details; your password is the same."
)
BY_KRAMA_TEAM = (
    "The Krama team changed the email or mobile you sign in with, so you've been signed out. "
    "Sign in again with your teacher code or your new details; your password is the same."
)
TEACHER = {"x-auth-role": "TEACHER"}


def _admin(client, admin):
    return {**_login(client, admin.email), "x-auth-role": "ADMIN"}


def _patch(client, headers, user_id, **body):
    return client.patch(f"/api/roster/people/{user_id}", json=body, headers=headers)


def _teacher(db, school, suffix, *, phone=None):
    teacher = _make_teacher(db, school, suffix)
    if phone:
        teacher.user.phone = phone
        db.commit()
    return teacher


def _sign_in(identifier) -> tuple[TestClient, int]:
    """A teacher signing in on a client of their own, so the admin's
    session in `client` is untouched. The caller closes it."""
    other = TestClient(app)
    other.__enter__()
    status = other.post(
        "/api/auth/login", json={"identifier": identifier, "password": PASSWORD, "signInAs": "TEACHER"}
    ).status_code
    return other, status


def _signs_in(identifier) -> bool:
    other, status = _sign_in(identifier)
    other.__exit__(None, None, None)
    return status == 200


def _rows(db, event, user_id=None):
    q = db.query(AuditLog).filter(AuditLog.event_type == event)
    if user_id:
        q = q.filter(AuditLog.user_id == user_id)
    return [r.event_data_json or "" for r in q.all()]


# --- the correction itself ---------------------------------------------------------------------


def test_a_school_admin_corrects_a_teachers_email_and_mobile(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "CT1")
    teacher = _teacher(db, school, "ct1-t", phone="9876500001")
    old_email = teacher.user.email
    headers = _admin(client, admin)

    done = _patch(client, headers, teacher.user_id, email="  Asha.Rao@ABCSchool.in ", mobile="+91 98765 00002")
    assert done.status_code == 200, done.text
    body = done.json()
    assert set(body["changed"]) == {"email", "mobile"}
    assert body["person"]["email"] == "asha.rao@abcschool.in"
    assert body["person"]["mobile"] == "9876500002"
    db.expire_all()
    stored = db.get(User, teacher.user_id)
    assert (stored.email, stored.phone) == ("asha.rao@abcschool.in", "9876500002")

    # The new ones sign the teacher in; the old ones no longer do.
    assert _signs_in("asha.rao@abcschool.in")
    assert _signs_in("9876500002")
    assert not _signs_in(old_email)
    assert not _signs_in("9876500001")
    # Their code still does.
    assert _signs_in(teacher.teacher_code)

    # The People list gives the mobile, for the dialog to show.
    listed = client.get("/api/roster/people", params={"role": "TEACHER"}, headers=headers).json()["people"]
    [row] = [p for p in listed if p["id"] == teacher.user_id]
    assert row["mobile"] == "9876500002"


def test_the_trail_holds_the_values_masked_and_the_teachers_own_row_only_what_changed(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "CT2")
    teacher = _teacher(db, school, "ct2-t", phone="9876500011")
    old_email = teacher.user.email
    headers = _admin(client, admin)

    assert _patch(client, headers, teacher.user_id, email="neha@abcschool.in", mobile="9876503210").status_code == 200
    edited = _rows(db, "roster.person_edited", admin.id)
    assert len(edited) == 1
    [mine] = edited
    details = json.loads(mine)
    assert set(details["changed"]) == {"email", "mobile"}
    assert details["from"] == {"email": f"{old_email[0]}***@example.com", "mobile": "******0011"}
    assert details["to"] == {"email": "n***@abcschool.in", "mobile": "******3210"}
    [theirs] = _rows(db, "account.details_changed_by_admin", teacher.user_id)
    assert set(json.loads(theirs)["changed"]) == {"email", "mobile"} and "from" not in json.loads(theirs)
    for raw in (mine, theirs):
        for whole in (old_email, "neha@abcschool.in", "9876500011", "9876503210"):
            assert whole not in raw


def test_an_empty_field_clears_it_and_the_code_still_signs_them_in(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "CT3")
    teacher = _teacher(db, school, "ct3-t", phone="9876500021")
    headers = _admin(client, admin)

    done = _patch(client, headers, teacher.user_id, email="", mobile="  ")
    assert done.status_code == 200, done.text
    assert set(done.json()["changed"]) == {"email", "mobile"}
    db.expire_all()
    stored = db.get(User, teacher.user_id)
    assert stored.email is None and stored.phone is None
    assert _signs_in(teacher.teacher_code)
    edited = _rows(db, "roster.person_edited", admin.id)
    assert len(edited) == 1 and json.loads(edited[0])["to"] == {"email": None, "mobile": None}


def test_the_same_value_again_changes_nothing_and_signs_no_one_out(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "CT4")
    teacher = _teacher(db, school, "ct4-t", phone="9876500031")
    headers = _admin(client, admin)
    them, status = _sign_in(teacher.user.email)
    try:
        assert status == 200
        done = _patch(
            client, headers, teacher.user_id, email=f"  {teacher.user.email.upper()} ", mobile="+91-98765-00031"
        )
        assert done.status_code == 200, done.text
        assert done.json()["changed"] == []
        assert them.get("/api/auth/me", headers=TEACHER).status_code == 200
        db.expire_all()
        assert db.get(User, teacher.user_id).session_invalidated_at is None
        assert _rows(db, "roster.person_edited", admin.id) == []
    finally:
        them.__exit__(None, None, None)


# --- the teacher's sign-ins end -----------------------------------------------------------------


def test_a_change_ends_the_teachers_sign_ins_and_a_new_one_works_at_once(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "CT5")
    teacher = _teacher(db, school, "ct5-t")
    headers = _admin(client, admin)
    them, status = _sign_in(teacher.user.email)
    try:
        assert status == 200
        assert them.get("/api/auth/me", headers=TEACHER).status_code == 200
        assert _patch(client, headers, teacher.user_id, email="ct5-new@abcschool.in").status_code == 200

        # The page they had open is signed out, with the sentence that says why.
        refused = them.get("/api/auth/me", headers=TEACHER)
        assert refused.status_code == 401
        assert refused.json()["detail"]["message"] == BY_SCHOOL_ADMIN
        db.expire_all()
        assert db.query(UserSession).filter(UserSession.user_id == teacher.user_id, UserSession.revoked_at.is_(None)).count() == 0
    finally:
        them.__exit__(None, None, None)

    # Signing in again straight away, in the same second, works.
    again, status = _sign_in("ct5-new@abcschool.in")
    try:
        assert status == 200
        assert again.get("/api/auth/me", headers=TEACHER).status_code == 200
    finally:
        again.__exit__(None, None, None)


def test_a_token_from_the_same_second_is_refused_by_its_ended_row(client, db_session):
    """The timestamp check compares whole seconds, so a token issued in the
    second of the change passes it; the ended session row refuses it."""
    db = db_session
    school, admin, _course = _world(db, "CT6")
    teacher = _teacher(db, school, "ct6-t", phone="9876500041")
    headers = _admin(client, admin)
    them, status = _sign_in(teacher.user.email)
    try:
        assert status == 200
        token = them.cookies.get(SESSION_COOKIE_NAMES["TEACHER"])
        issued = decode_token(token)["iat"]
        assert _patch(client, headers, teacher.user_id, mobile="9876500042").status_code == 200
        # As if the change had come in the same second the token was issued.
        from datetime import datetime, timezone

        db.expire_all()
        stored = db.get(User, teacher.user_id)
        same_second = datetime.fromtimestamp(issued, tz=timezone.utc)
        stored.session_invalidated_at = same_second
        # The row ended at that instant too, and the teacher's own record of
        # the change says so (the reason is matched to it, to the second), so
        # the sentence can't depend on how long the run took (NEW-P6-10).
        for row in db.query(UserSession).filter(UserSession.user_id == teacher.user_id):
            row.revoked_at = row.revoked_at and same_second
        for row in db.query(AuditLog).filter(
            AuditLog.user_id == teacher.user_id, AuditLog.event_type == "account.details_changed_by_admin"
        ):
            row.event_data_json = json.dumps({**json.loads(row.event_data_json), "sessionsEndedAt": same_second.isoformat()})
        db.commit()
        refused = them.get("/api/auth/me", headers=TEACHER)
        assert refused.status_code == 401
        assert refused.json()["detail"]["message"] == BY_SCHOOL_ADMIN
    finally:
        them.__exit__(None, None, None)


def test_the_reason_is_found_by_its_stamp_and_says_who(client, db_session):
    """Matched to session_invalidated_at by the stamp in the teacher's own row,
    not by when the row was written (on Postgres, its transaction's start):
    a row dated half a minute earlier still matches. A later name correction
    doesn't hide it. The Super Admin is "the Krama team"."""
    from datetime import timedelta

    db = db_session
    school, admin, _course = _world(db, "CT14")
    teacher = _teacher(db, school, "ct14-t")
    sa = _make_super_admin(db, "ct14")
    sa_headers = {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}
    them, status = _sign_in(teacher.user.email)
    try:
        assert status == 200
        assert _patch(client, sa_headers, teacher.user_id, email="ct14-new@abcschool.in").status_code == 200
        db.expire_all()
        own_rows = db.query(AuditLog).filter(
            AuditLog.user_id == teacher.user_id, AuditLog.event_type == "account.details_changed_by_admin"
        ).all()
        assert len(own_rows) == 1
        row = own_rows[0]
        assert "sessionsEndedAt" in json.loads(row.event_data_json)
        row.created_at = row.created_at - timedelta(seconds=30)
        db.commit()
        # A name corrected afterwards: a newer row, and no sign-out.
        headers = _admin(client, admin)
        assert _patch(client, headers, teacher.user_id, fullName="Teacher Ct14 Renamed").status_code == 200
        refused = them.get("/api/auth/me", headers=TEACHER)
        assert refused.status_code == 401
        assert refused.json()["detail"]["message"] == BY_KRAMA_TEAM
    finally:
        them.__exit__(None, None, None)


def test_a_later_sign_out_of_all_devices_keeps_its_own_sentence(client, db_session):
    from datetime import datetime, timedelta, timezone

    db = db_session
    school, admin, _course = _world(db, "CT15")
    teacher = _teacher(db, school, "ct15-t")
    them, status = _sign_in(teacher.user.email)
    try:
        assert status == 200
        assert _patch(client, _admin(client, admin), teacher.user_id, mobile="9876500151").status_code == 200
        # Then every device signed out again, later, for another reason.
        db.expire_all()
        stored = db.get(User, teacher.user_id)
        stored.session_invalidated_at = datetime.now(timezone.utc) + timedelta(seconds=5)
        db.commit()
        refused = them.get("/api/auth/me", headers=TEACHER)
        assert refused.status_code == 401
        assert refused.json()["detail"]["message"] == ALL_DEVICES
    finally:
        them.__exit__(None, None, None)


# --- what is refused -------------------------------------------------------------------------------


def test_a_taken_email_or_mobile_gets_one_sentence_whoever_holds_it(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "CT7")
    other_school, _other_admin, _ = _world(db, "CT7X")
    teacher = _teacher(db, school, "ct7-t", phone="9876500051")
    colleague = _teacher(db, school, "ct7-c", phone="9876500052")
    stranger = _teacher(db, other_school, "ct7-x", phone="9876500053")
    kid = _kid(db, school, "ct7-k")
    kid.user.email = "ct7-kid@abcschool.in"
    db.commit()
    before = (teacher.user.email, teacher.user.phone)
    headers = _admin(client, admin)
    # A second admin of the school types the mobiles, so neither admin
    # reaches the pause on refusals (tested on its own below). Signed in
    # after the admin's emails: one client holds one admin at a time.
    fellow = _make_school_admin(db, school, "ct7-fellow")

    for email in (colleague.user.email, stranger.user.email.upper(), "ct7-kid@abcschool.in", admin.email):
        refused = _patch(client, headers, teacher.user_id, email=email)
        assert refused.status_code == 422, email
        assert refused.json()["detail"]["message"] == EMAIL_NOT_ACCEPTED
    fellow_headers = _admin(client, fellow)
    for mobile in ("9876500052", "+91 98765 00053"):
        refused = _patch(client, fellow_headers, teacher.user_id, mobile=mobile)
        assert refused.status_code == 422, mobile
        assert refused.json()["detail"]["message"] == MOBILE_NOT_ACCEPTED
    # A name typed with a taken email saves nothing at all.
    refused = _patch(client, fellow_headers, teacher.user_id, fullName="Renamed", email=colleague.user.email)
    assert refused.status_code == 422

    db.expire_all()
    stored = db.get(User, teacher.user_id)
    assert (stored.email, stored.phone) == before and stored.full_name == "Teacher ct7-t"
    assert stored.session_invalidated_at is None
    assert _rows(db, "roster.person_edited", admin.id) == []
    rejected = _rows(db, "roster.person_edit_contact_rejected", admin.id) + _rows(
        db, "roster.person_edit_contact_rejected", fellow.id
    )
    assert len(rejected) == 7
    assert sorted(json.loads(r)["field"] for r in rejected) == ["email"] * 5 + ["mobile"] * 2
    for raw in rejected:
        assert "@" not in raw and "98765" not in raw


@pytest.mark.parametrize(
    "n, body, sentence",
    [
        (1, {"email": "asha.abcschool.in"}, "Email doesn't look like an email address."),
        (2, {"email": "asha @abcschool.in"}, "Email doesn't look like an email address."),
        (3, {"email": "@abcschool.in"}, "Email doesn't look like an email address."),
        (4, {"email": "a" * 141 + "@school.in"}, "Keep the email to 150 characters."),
        (5, {"mobile": "12345"}, "Mobile must be a 10-digit Indian mobile number."),
        (6, {"mobile": "5876500061"}, "Mobile must be a 10-digit Indian mobile number."),
    ],
)
def test_a_badly_typed_email_or_mobile_is_refused_with_the_workbooks_sentence(client, db_session, n, body, sentence):
    db = db_session
    school, admin, _course = _world(db, f"CT8{n}")
    teacher = _teacher(db, school, f"ct8{n}-t", phone=f"987650006{n}")
    before = (teacher.user.email, teacher.user.phone)
    refused = _patch(client, _admin(client, admin), teacher.user_id, **body)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["message"] == sentence
    db.expire_all()
    assert (db.get(User, teacher.user_id).email, db.get(User, teacher.user_id).phone) == before


def test_an_email_of_150_characters_is_kept(client, db_session):
    """The column's own length: on Postgres one longer is a DataError, so the
    check above must come first (run on both databases)."""
    db = db_session
    school, admin, _course = _world(db, "CT9")
    teacher = _teacher(db, school, "ct9-t")
    email = "b" * 140 + "@school.in"
    assert len(email) == 150
    done = _patch(client, _admin(client, admin), teacher.user_id, email=email)
    assert done.status_code == 200, done.text
    db.expire_all()
    assert db.get(User, teacher.user_id).email == email


def test_only_a_teachers_contact_is_corrected_here(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "CT10")
    kid = _kid(db, school, "ct10-k")
    fellow = _make_school_admin(db, school, "ct10-fellow")
    sa = _make_super_admin(db, "ct10")
    headers = _admin(client, admin)

    for body in ({"email": "kid@abcschool.in"}, {"mobile": "9876500071"}, {"email": ""}):
        refused = _patch(client, headers, kid.user_id, **body)
        assert refused.status_code == 422
        assert refused.json()["detail"]["message"] == "Only a teacher's email and mobile can be corrected here."
    # Not even the Super Admin changes a School Admin's email this way.
    sa_headers = {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}
    refused = _patch(client, sa_headers, fellow.id, email="fellow@abcschool.in")
    assert refused.status_code == 422
    assert refused.json()["detail"]["message"] == "Only a teacher's email and mobile can be corrected here."
    db.expire_all()
    assert db.get(User, kid.user_id).email is None
    assert db.get(User, fellow.id).email == "admin-ct10-fellow@example.com"


def test_another_schools_admin_gets_not_found_and_the_super_admin_needs_no_own_code(client, db_session):
    db = db_session
    school, admin, _course = _world(db, "CT11")
    _other_school, other_admin, _ = _world(db, "CT11X")
    teacher = _teacher(db, school, "ct11-t")
    sa = _make_super_admin(db, "ct11")

    refused = _patch(client, _admin(client, other_admin), teacher.user_id, email="ct11@abcschool.in")
    assert refused.status_code == 404
    db.expire_all()
    assert db.get(User, teacher.user_id).email == "teacher-ct11-t@example.com"

    sa_headers = {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}
    done = _patch(client, sa_headers, teacher.user_id, email="ct11@abcschool.in", mobile="9876500081")
    assert done.status_code == 200, done.text
    assert set(done.json()["changed"]) == {"email", "mobile"}


# --- a clash only the database saw ------------------------------------------------------------------


def test_an_address_taken_after_the_check_gets_the_email_sentence(client, db_session, monkeypatch):
    """Another school gave the address away after the check (the school lock
    doesn't hold other schools): the unique index refuses it, and the route
    looks again to say which, never "that code was taken"."""
    from app.api import routes_roster

    db = db_session
    school, admin, _course = _world(db, "CT12")
    other_school, _other_admin, _ = _world(db, "CT12X")
    teacher = _teacher(db, school, "ct12-t")
    holder = _teacher(db, other_school, "ct12-x")
    headers = _admin(client, admin)
    real = getattr(routes_roster, "_contact_taken", None)  # None before #290: the test then fails by its asserts
    calls = []

    def first_look_misses(db_, target_id, email, mobile):
        calls.append(email)
        return None if len(calls) == 1 or real is None else real(db_, target_id, email, mobile)

    monkeypatch.setattr(routes_roster, "_contact_taken", first_look_misses, raising=False)
    refused = _patch(client, headers, teacher.user_id, fullName="Renamed", email=holder.user.email)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["message"] == EMAIL_NOT_ACCEPTED
    assert len(calls) == 2
    db.expire_all()
    stored = db.get(User, teacher.user_id)
    assert stored.email == "teacher-ct12-t@example.com" and stored.full_name == "Teacher ct12-t"
    assert stored.session_invalidated_at is None
    [rejected] = _rows(db, "roster.person_edit_contact_rejected", admin.id)
    assert json.loads(rejected)["field"] == "email"


def test_a_refusal_the_second_look_cant_explain_says_to_try_again(client, db_session, monkeypatch):
    from app.api import routes_roster

    db = db_session
    school, admin, _course = _world(db, "CT13")
    other_school, _other_admin, _ = _world(db, "CT13X")
    teacher = _teacher(db, school, "ct13-t")
    holder = _teacher(db, other_school, "ct13-x")
    monkeypatch.setattr(routes_roster, "_contact_taken", lambda *args: None, raising=False)
    refused = _patch(client, _admin(client, admin), teacher.user_id, fullName="Typed Name", email=holder.user.email)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "EDIT_NOT_SAVED"
    # The name as it is on Krama, not the one typed and not saved.
    assert refused.json()["detail"]["message"] == (
        "Teacher ct13-t's details couldn't be saved just now. Open them again, check them and save."
    )


# --- the pause on refusals ------------------------------------------------------------------------


def test_five_refusals_in_an_hour_pause_contact_changes(client, db_session, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.api import routes_roster

    db = db_session
    school, admin, _course = _world(db, "CT16")
    other_school, _other_admin, _ = _world(db, "CT16X")
    teacher = _teacher(db, school, "ct16-t", phone="9876500161")
    holders = [_teacher(db, other_school, f"ct16-x{i}") for i in range(5)]
    headers = _admin(client, admin)
    for holder in holders:
        assert _patch(client, headers, teacher.user_id, email=holder.user.email).status_code == 422

    # The sixth try, even with an address nobody has, is paused, looks
    # nothing up and leaves no row (so the pause can't keep itself going).
    looked = []
    real = getattr(routes_roster, "_contact_taken", None)

    def counting(*args):
        looked.append(args)
        return real(*args) if real else None

    monkeypatch.setattr(routes_roster, "_contact_taken", counting, raising=False)
    paused = _patch(client, headers, teacher.user_id, email="ct16-free@abcschool.in")
    assert paused.status_code == 429, paused.text
    assert paused.json()["detail"]["code"] == "CONTACT_CHANGES_PAUSED"
    assert paused.json()["detail"]["message"] == (
        "5 emails or mobiles you typed were refused in the last hour, so a teacher's email and mobile can't be "
        "changed for 60 minutes. Check the details with the teacher before trying again."
    )
    assert looked == []
    assert len(_rows(db, "roster.person_edit_contact_rejected", admin.id)) == 5
    # A name, or clearing a mobile, still goes ahead.
    assert _patch(client, headers, teacher.user_id, fullName="Teacher Ct16 Renamed").status_code == 200
    assert _patch(client, headers, teacher.user_id, mobile="").status_code == 200
    # Another admin isn't paused.
    fellow = _make_school_admin(db, school, "ct16-fellow")
    with TestClient(app) as other:
        assert _patch(other, _admin(other, fellow), teacher.user_id, mobile="9876500162").status_code == 200

    # The wait is counted from the oldest refusal: half a minute left is "a minute".
    db.expire_all()
    rows = db.query(AuditLog).filter(
        AuditLog.user_id == admin.id, AuditLog.event_type == "roster.person_edit_contact_rejected"
    ).all()
    for row in rows:
        row.created_at = datetime.now(timezone.utc) - timedelta(minutes=59, seconds=30)
    db.commit()
    paused = _patch(client, headers, teacher.user_id, email="ct16-free@abcschool.in")
    assert paused.status_code == 429
    assert "can't be changed for a minute." in paused.json()["detail"]["message"]

    # An hour on, it goes ahead.
    for row in rows:
        row.created_at = datetime.now(timezone.utc) - timedelta(hours=1, minutes=1)
    db.commit()
    done = _patch(client, headers, teacher.user_id, email="ct16-free@abcschool.in")
    assert done.status_code == 200, done.text


# --- an old workbook after a correction -------------------------------------------------------------


def test_a_workbook_row_with_a_teachers_old_details_is_a_problem_not_a_second_teacher(client, db_session):
    from app.models import Teacher
    from tests.test_school_setup import _post, _xlsx

    db = db_session
    school, admin, _course = _world(db, "CT17")
    corrected = _teacher(db, school, "ct17-a", phone="9876500171")
    corrected.user.full_name = "Asha Rao"
    bare = _teacher(db, school, "ct17-b")
    bare.user.full_name = "Vikram Shah"
    bare.user.email = None
    db.commit()
    headers = _admin(client, admin)
    teachers_before = db.query(Teacher).filter(Teacher.school_id == school.id).count()

    data = _xlsx(
        teachers=[
            ("Asha  Rao", "asha.old@abcschool.in", "", "", "5A"),
            ("Vikram Shah", "", "9876500172", "", "5B"),
            # Her details as Krama has them now: fine.
            ("Asha Rao", corrected.user.email, "", "", "5C"),
        ]
    )
    body = _post(client, headers, "setup/check", data).json()
    assert not body["ok"]
    got = {p["row"]: p["message"] for p in body["problems"] if p["sheet"] == "Teachers"}
    assert set(got) == {2, 3}, body["problems"]
    assert got[2] == (
        "Asha Rao is already on Krama at this school with a different email or mobile. If this row is them, write "
        "the email and mobile shown under Teachers & Students, or correct them there first with Edit. If this is a "
        "different teacher with the same name, give them a different name in the workbook, for example with a "
        "middle initial, and upload it again."
    )
    assert got[3] == (
        "Vikram Shah is already on Krama at this school, without an email or mobile. If this row is them, leave "
        "Email and Mobile blank, or add them there first with Edit under Teachers & Students. If this is a "
        "different teacher with the same name, give them a different name in the workbook, for example with a "
        "middle initial, and upload it again."
    )
    # And the import makes no second Asha or Vikram.
    refused = _post(client, headers, "setup/import", data)
    assert refused.status_code == 422
    db.expire_all()
    assert db.query(Teacher).filter(Teacher.school_id == school.id).count() == teachers_before


def test_the_namesake_sentences_way_through_works_a_middle_initial_is_a_new_teacher(client, db_session):
    """Phase 6 F4 (#9): the refusal now says to give the second teacher a
    different name in the workbook. That has to be true: the same row with a
    middle initial checks clean and imports as a new teacher."""
    from app.models import Teacher
    from tests.test_school_setup import _post, _xlsx

    db = db_session
    school, admin, _course = _world(db, "CT18")
    existing = _teacher(db, school, "ct18-a", phone="9876500181")
    existing.user.full_name = "Asha Rao"
    db.commit()
    headers = _admin(client, admin)
    teachers_before = db.query(Teacher).filter(Teacher.school_id == school.id).count()

    refused = _post(client, headers, "setup/check", _xlsx(teachers=[("Asha Rao", "asha.second@abcschool.in", "", "", "5A")])).json()
    assert not refused["ok"]
    assert "for example with a middle initial" in refused["problems"][0]["message"]

    data = _xlsx(teachers=[("Asha K Rao", "asha.second@abcschool.in", "", "", "5A")])
    body = _post(client, headers, "setup/check", data).json()
    assert body["ok"], body["problems"]
    assert body["newTeachers"] == 1
    assert _post(client, headers, "setup/import", data).status_code == 200
    db.expire_all()
    assert db.query(Teacher).filter(Teacher.school_id == school.id).count() == teachers_before + 1
