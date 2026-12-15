"""Phase 5 Batch 3 (NEW-P5-3, NEW-P5-4, P5-D4; 15 Dec 2026): first passwords
are cheaper to make, and an import makes them before it locks the school.

Before: every first password was hashed at 12 bcrypt rounds (268 ms each in
the sandbox), and the School Setup import did all of that while holding the
school's row lock. A 500-person import took 142.8 s, 97% of it hashing, and
the lock blocks every new row in that school (practice, papers, reports,
people) for the whole time.

Now:
  * A password Krama generates, which its owner must replace at first sign-in,
    is hashed at 8 rounds (security.hash_first_password): an account's first
    password, an admin's reset, a reset of two-factor, a new code before first
    sign-in, New Slips. A password a person chooses stays at 12.
  * Sign-in costs at least one full-cost verify whatever the stored hash, so
    the cheaper hash does not tell a guesser which codes have not signed in
    yet (security.verify_sign_in_password, as A7 did for unknown codes).
  * The import plans once without the lock, refuses there if it would be
    refused anyway, hashes one first password per new person, then locks
    the school, plans again and creates. Each new person takes one prepared
    password; no two people share one; a person the second plan adds is
    hashed under the lock as before; prepared passwords left over are thrown
    away.
"""
import ast
import inspect

from sqlalchemy.orm import Query, Session

from app.models import AuditLog, School, Student, User
from tests.test_learning import _login
from tests.test_school_setup import _post, _student_login, _world, _xlsx

AD = {"x-auth-role": "ADMIN"}


def _rounds(password_hash: str) -> int:
    return int(password_hash.split("$")[2])


def _import(client, db, tag, teachers=(), students=(), before=None, **extra):
    """Sets up a school, signs its admin in, then imports. `before` runs
    just before the import is sent (a spy installed there sees only it)."""
    school, admin, course = _world(db, tag)
    headers = {**_login(client, admin.email), **AD}
    if before is not None:
        before()
    response = _post(client, headers, "setup/import", _xlsx(list(teachers), list(students)))
    return school, admin, headers, response


def _users_of(db, school):
    db.expire_all()
    students = db.query(User).join(Student, Student.user_id == User.id).filter(Student.school_id == school.id).all()
    from app.models import Teacher

    teachers = db.query(User).join(Teacher, Teacher.user_id == User.id).filter(Teacher.school_id == school.id).all()
    return teachers + students


# --- 8 rounds for generated first passwords ----------------------------------


def test_an_imports_first_passwords_are_cheaper_and_still_sign_in(client, db_session):
    """Fails on a045b6e: the hashes are at 12 rounds."""
    school, _admin, _h, response = _import(
        client,
        db_session,
        "P5B3A",
        teachers=[("Anil Rao", "anil.p5b3a@example.com", "", "Maths", "5A")],
        students=[("Asha P5B3A", 5, "A", 1), ("Ravi P5B3A", 5, "A", 2)],
    )
    assert response.status_code == 200, response.text
    users = _users_of(db_session, school)
    assert len(users) == 3
    assert {_rounds(u.password_hash) for u in users} == {8}
    assert all(u.must_change_password for u in users)
    slip = next(c for c in response.json()["created"] if c["fullName"] == "Asha P5B3A")
    assert _student_login(slip["code"], slip["initialPassword"]) == 200
    assert _student_login(slip["code"], "not-the-password") == 401


def test_every_other_generated_password_is_cheaper_too(client, db_session):
    """Fails on a045b6e. One at a time, an admin's reset, New Slips and a new
    code before first sign-in. (A reset of two-factor is held to the same
    rule by the source check below.)"""
    from tests.test_p4b2_edit_person import _ensure_prefix, _kid, _patch

    school, admin, _course = _world(db_session, "P5B3B")
    headers = {**_login(client, admin.email), **AD}

    made = client.post("/api/roster/people", json={"role": "TEACHER", "fullName": "Mira Iyer"}, headers=headers)
    assert made.status_code == 200, made.text
    teacher = db_session.get(User, made.json()["id"])
    db_session.refresh(teacher)
    assert _rounds(teacher.password_hash) == 8 and teacher.must_change_password

    reset = client.post(f"/api/roster/people/{teacher.id}/reset-password", headers=headers)
    assert reset.status_code == 200, reset.text
    db_session.refresh(teacher)
    assert _rounds(teacher.password_hash) == 8 and teacher.must_change_password

    kid = _kid(db_session, school, "p5b3b-a")
    slips = client.post("/api/roster/sections/slips", headers=headers, json={"className": "5", "section": "A"})
    assert slips.status_code == 200, slips.text
    db_session.expire_all()
    kid_user = db_session.get(User, kid.user_id)
    assert _rounds(kid_user.password_hash) == 8 and kid_user.must_change_password
    [slip] = [s for s in slips.json()["slips"] if s["code"] == "STU-p5b3b-a"]
    assert _student_login("STU-p5b3b-a", slip["initialPassword"]) == 200

    other = _kid(db_session, school, "p5b3b-b")
    prefix = school.code_prefix or _ensure_prefix(db_session, school)
    edited = _patch(client, headers, other.user_id, code=f"{prefix}-0731")
    assert edited.status_code == 200, edited.text
    db_session.expire_all()
    other_user = db_session.get(User, other.user_id)
    assert _rounds(other_user.password_hash) == 8 and other_user.must_change_password


def test_a_password_the_person_chooses_keeps_the_full_cost(client, db_session):
    """(guard) The first password is replaced at first sign-in, and the
    chosen one is hashed at 12 rounds."""
    from tests.test_first_password import OWN_PASSWORD, _change, _new_person, _sign_in

    person = _new_person(client, db_session, "p5b3c", "TEACHER")
    assert _sign_in(client, person["code"] if person.get("code") else person["email"], person["initialPassword"]).status_code == 200
    changed = _change(client, "TEACHER", person["initialPassword"], OWN_PASSWORD)
    assert changed.status_code == 200, changed.text
    db_session.expire_all()
    user = db_session.get(User, person["id"])
    assert _rounds(user.password_hash) == 12 and not user.must_change_password


def test_every_place_that_issues_a_password_uses_the_cheaper_hash_and_forces_a_change():
    """(guard, read from the source) Each assignment of a password hash in the
    roster routes uses hash_first_password (or a pair prepared with it), and
    the same function sets must_change_password = True. A new place that
    issues a password the person keeps must not use the cheaper hash."""
    from app.api import routes_roster

    tree = ast.parse(inspect.getsource(routes_roster))
    found = {}
    for func in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        hashes, forced = [], False
        for node in ast.walk(func):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "password_hash" for t in node.targets):
                hashes.append(ast.unparse(node.value))
            if isinstance(node, ast.keyword) and node.arg == "password_hash":
                hashes.append(ast.unparse(node.value))
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "must_change_password" for t in node.targets):
                forced = forced or ast.unparse(node.value) == "True"
            if isinstance(node, ast.keyword) and node.arg == "must_change_password":
                forced = forced or ast.unparse(node.value) == "True"
        if hashes:
            found[func.name] = (hashes, forced)
    assert set(found) == {"_create_person", "reset_person_password", "reset_person_two_factor", "edit_person", "section_slips"}
    # New Slips does not set the flag: it reissues only for students whose
    # flag is already set, and skips anyone who has chosen their own.
    slips_source = inspect.getsource(routes_roster.section_slips)
    assert "if not person.must_change_password:" in slips_source and "continue" in slips_source
    found["section_slips"] = (found["section_slips"][0], True)
    for name, (hashes, forced) in found.items():
        assert forced, name
        for value in hashes:
            assert value.startswith("hash_first_password(") or value == "initial_hash", (name, value)
    assert "hash_password(" not in inspect.getsource(routes_roster)


# --- Sign-in costs the same whatever the hash --------------------------------


def test_a_wrong_password_against_a_cheaper_hash_still_costs_a_full_verify(client, db_session, monkeypatch):
    """Fails on a045b6e (no such padding: an 8-round hash answers a wrong
    password about 16 times faster, telling a guesser which codes have not
    signed in yet). Counted, not timed."""
    from app.core import security
    from app.services import auth_service
    from tests.test_p4b2_edit_person import _kid

    school, _admin, _course = _world(db_session, "P5B3D")
    from passlib.hash import bcrypt

    fresh = _kid(db_session, school, "p5b3d-new")
    fresh.user.password_hash = bcrypt.using(rounds=8).hash("Kx7mPq2rTs9v")
    settled = _kid(db_session, school, "p5b3d-old")
    settled.user.must_change_password = False
    db_session.commit()

    dummies = []
    real = security.verify_dummy_password
    monkeypatch.setattr(security, "verify_dummy_password", lambda: dummies.append(1) or real())
    monkeypatch.setattr(auth_service, "verify_dummy_password", lambda: dummies.append(1) or real())

    def attempts(code, password):
        dummies.clear()
        status = _student_login(code, password)
        return status, len(dummies)

    assert attempts("STU-p5b3d-new", "wrong-password") == (401, 1)  # cheap hash, padded
    assert attempts("STU-p5b3d-old", "wrong-password") == (401, 0)  # full-cost hash already
    assert attempts("STU-p5b3d-nobody", "wrong-password") == (401, 1)  # no such code (A7)
    assert attempts("STU-p5b3d-new", "Kx7mPq2rTs9v")[0] == 200  # the right one still signs in


# --- The import hashes before it locks ---------------------------------------


def _spy_order(monkeypatch, events=None):
    """Records each bcrypt hash ("hash", at any cost) and each row lock
    ("lock"), in order. Watches bcrypt itself, so the same spy works on the
    code before this batch."""
    from passlib.hash import bcrypt

    events = [] if events is None else events
    real_checksum = bcrypt._calc_checksum
    real_lock = Query.with_for_update

    def hashing(self, secret):
        events.append("hash")
        return real_checksum(self, secret)

    def locking(self, *args, **kwargs):
        events.append("lock")
        return real_lock(self, *args, **kwargs)

    monkeypatch.setattr(bcrypt, "_calc_checksum", hashing)
    monkeypatch.setattr(Query, "with_for_update", locking)
    return events


def test_the_import_hashes_every_first_password_before_it_locks_the_school(client, db_session, monkeypatch):
    """Fails on a045b6e: every hash came after the lock."""
    school, admin, _course = _world(db_session, "P5B3E")
    headers = {**_login(client, admin.email), **AD}
    events = _spy_order(monkeypatch)
    response = _post(
        client,
        headers,
        "setup/import",
        _xlsx([("Neel Shah", "neel.p5b3e@example.com", "", "Maths", "5A")], [("Kavya P5B3E", 5, "A", 1), ("Ira P5B3E", 5, "A", 2)]),
    )
    assert response.status_code == 200, response.text
    assert "lock" in events
    first_lock = events.index("lock")
    assert events.count("hash") == 3
    assert "hash" not in events[first_lock:]


def test_each_new_person_gets_their_own_first_password(client, db_session, monkeypatch):
    """(guard) One hash per new person, none shared: as before, now through
    the prepared pool."""
    events = []
    school, _admin, _h, response = _import(
        client,
        db_session,
        "P5B3F",
        students=[(f"Child {i} P5B3F", 5, "A", i + 1) for i in range(5)],
        before=lambda: _spy_order(monkeypatch, events),
    )
    assert response.status_code == 200, response.text
    created = response.json()["created"]
    assert events.count("hash") == len(created) == 5
    assert len({c["initialPassword"] for c in created}) == 5
    hashes = [u.password_hash for u in _users_of(db_session, school)]
    assert len(set(hashes)) == 5
    for slip in created[:2]:
        assert _student_login(slip["code"], slip["initialPassword"]) == 200


def _plans_that_differ(monkeypatch, change, which=1):
    """Changes the import's first plan (made without the lock), or with
    which=2 the plan made under the lock."""
    from app.services import school_setup_service as setup

    real = setup.make_plan
    calls = []

    def make_plan(db, school, *args, **kwargs):
        plan = real(db, school, *args, **kwargs)
        calls.append(1)
        if len(calls) == which:
            change(plan)
        return plan

    monkeypatch.setattr(setup, "make_plan", make_plan)
    return calls


def test_a_person_the_locked_plan_adds_is_still_given_a_working_password(client, db_session, monkeypatch):
    """New: the unlocked plan saw one person fewer (here, faked): the extra
    one is hashed under the lock, as before, and signs in. (The code before
    this batch plans once, so this fails there by design.)"""
    calls = _plans_that_differ(monkeypatch, lambda plan: plan.students.pop())
    school, _admin, _h, response = _import(
        client, db_session, "P5B3G", students=[("Arjun P5B3G", 5, "A", 1), ("Bela P5B3G", 5, "A", 2)]
    )
    assert response.status_code == 200, response.text
    assert len(calls) == 2
    created = response.json()["created"]
    assert sorted(c["fullName"] for c in created) == ["Arjun P5B3G", "Bela P5B3G"]
    assert {_rounds(u.password_hash) for u in _users_of(db_session, school)} == {8}
    for slip in created:
        assert _student_login(slip["code"], slip["initialPassword"]) == 200


def test_a_person_the_locked_plan_drops_leaves_no_account_behind(client, db_session, monkeypatch):
    """New: the unlocked plan saw one person more (here, faked as an extra
    row): one prepared password goes unused and is thrown away; no account
    is made for anyone not in the plan made under the lock. (The code before
    this batch plans once, so this fails there by design.)"""
    from copy import copy

    def add_ghost(plan):
        ghost = copy(plan.students[0])
        ghost.full_name = "Ghost P5B3H"
        plan.students.append(ghost)

    events = []
    _plans_that_differ(monkeypatch, add_ghost)
    school, _admin, _h, response = _import(
        client, db_session, "P5B3H", students=[("Chitra P5B3H", 5, "A", 1)], before=lambda: _spy_order(monkeypatch, events)
    )
    assert response.status_code == 200, response.text
    assert [c["fullName"] for c in response.json()["created"]] == ["Chitra P5B3H"]
    assert events.count("hash") == 2  # two prepared, one used
    db_session.expire_all()
    assert db_session.query(User).filter(User.full_name == "Ghost P5B3H").count() == 0
    assert len(_users_of(db_session, school)) == 1


# --- Refusals are unchanged ---------------------------------------------------


def _refusals(db, school):
    db.expire_all()
    rows = db.query(AuditLog).filter(AuditLog.event_type == "roster.school_setup_import_refused").all()
    return [r for r in rows if school.id in (r.event_data_json or "")]


def test_a_refused_import_hashes_nothing_and_is_recorded_once(client, db_session, monkeypatch):
    """(guard) A workbook with rows to fix is refused before any password is
    made, with one audit row, as before."""
    events = []
    school, _admin, _h, response = _import(
        client,
        db_session,
        "P5B3I",
        students=[("Dev P5B3I", 5, "A", 1), ("", 5, "A", 2)],
        before=lambda: _spy_order(monkeypatch, events),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "SETUP_HAS_PROBLEMS"
    assert events.count("hash") == 0
    assert len(_refusals(db_session, school)) == 1
    assert _users_of(db_session, school) == []


def test_an_unconfirmed_import_hashes_nothing_and_is_recorded_once(client, db_session, monkeypatch):
    """(guard) Same-name students not confirmed: refused before hashing,
    one audit row."""
    from tests.test_p4b2_edit_person import _kid

    school, admin, _course = _world(db_session, "P5B3J")
    _kid(db_session, school, "p5b3j-x", section="B", name="Same Name P5B3J")
    headers = {**_login(client, admin.email), **AD}
    events = _spy_order(monkeypatch)
    response = _post(client, headers, "setup/import", _xlsx([], [("Same Name P5B3J", 5, "A", 1)]))
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "SETUP_NEEDS_CONFIRM"
    assert events.count("hash") == 0
    assert len(_refusals(db_session, school)) == 1


# --- A Super Admin's own code (R4-2) is checked before the hashing ------------


def _sa_import(client, db, tag, own):
    from tests.test_r4_2_own_code import _sa

    school, _admin, _course = _world(db, tag)
    sa, headers = _sa(client, db, tag)
    form = {"schoolId": school.id, **({"ownCode": own(db, sa)} if own else {})}
    return school, sa, headers, form


def _send(client, headers, form, students):
    return client.post(
        "/api/roster/setup/import",
        headers=headers,
        data=form,
        files={"file": ("setup.xlsx", _xlsx([], students), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )


def test_a_super_admins_code_is_checked_before_any_password_is_hashed(client, db_session, monkeypatch):
    """Fails on a045b6e (there the school was locked before the hashing).
    The code is a time-step code: checked after minutes of hashing it would
    have expired."""
    from app.api import routes_roster
    from tests.own_code import own_code

    school, _sa_user, headers, form = _sa_import(client, db_session, "P5B3K", own_code)
    events = _spy_order(monkeypatch)
    real_check = routes_roster.own_code_if_super_admin

    def checking(*args, **kwargs):
        events.append("code")
        return real_check(*args, **kwargs)

    monkeypatch.setattr(routes_roster, "own_code_if_super_admin", checking)
    real_commit = Session.commit

    def committing(self):
        events.append("commit")
        return real_commit(self)

    monkeypatch.setattr(Session, "commit", committing)
    response = _send(client, headers, form, [("Esha P5B3K", 5, "A", 1), ("Farid P5B3K", 5, "A", 2)])
    assert response.status_code == 200, response.text
    assert events.count("code") == 1 and events.count("hash") == 2
    # code checked, its use committed, then the hashing with no transaction
    # open, then the lock.
    assert events.index("code") < events.index("commit") < events.index("hash") < events.index("lock")


def test_a_wrong_super_admin_code_hashes_nothing_and_imports_nothing(client, db_session, monkeypatch):
    """(guard) Refused in words, before any password is made."""
    from tests.test_r4_2_own_code import _wrong

    school, _sa_user, headers, form = _sa_import(client, db_session, "P5B3L", _wrong)
    events = _spy_order(monkeypatch)
    response = _send(client, headers, form, [("Gita P5B3L", 5, "A", 1)])
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "INVALID_CODE"
    assert events.count("hash") == 0
    assert _users_of(db_session, school) == []


def test_a_super_admins_code_works_once_across_the_import(client, db_session, monkeypatch):
    """(guard) Its use is written before the reload under the lock, so it
    is kept and committed with the import: the same code is refused for a
    second import, and that one hashes nothing."""
    from tests.own_code import own_code

    school, _sa_user, headers, form = _sa_import(client, db_session, "P5B3M", own_code)
    first = _send(client, headers, form, [("Hari P5B3M", 5, "A", 1)])
    assert first.status_code == 200, first.text
    events = _spy_order(monkeypatch)
    again = _send(client, headers, form, [("Indu P5B3M", 5, "A", 2)])
    assert again.status_code == 400, again.text
    assert again.json()["detail"]["code"] == "CODE_ALREADY_USED"
    assert events.count("hash") == 0
    assert sorted(u.full_name for u in _users_of(db_session, school)) == ["Hari P5B3M"]


def test_a_code_stays_spent_when_the_plan_under_the_lock_is_refused(client, db_session, monkeypatch):
    """New: the use of a Super Admin's code is committed before the hashing,
    so a refusal under the lock (the roster changed meanwhile) does not give
    the code back. (Before this batch it was rolled back with the refusal.)"""
    from tests.own_code import own_code

    school, _sa_user, headers, form = _sa_import(client, db_session, "P5B3N", own_code)

    from app.services.school_setup_service import Problem

    def add_problem(plan):  # as if a row went wrong between the two plans
        plan.problems.append(Problem("Students", 2, "Roll Number 1 is now taken in 5A."))

    _plans_that_differ(monkeypatch, add_problem, which=2)
    refused = _send(client, headers, form, [("Jaya P5B3N", 5, "A", 1)])
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "SETUP_HAS_PROBLEMS"
    again = _send(client, headers, form, [("Jaya P5B3N", 5, "A", 1)])
    assert again.status_code == 400, again.text
    assert again.json()["detail"]["code"] == "CODE_ALREADY_USED"
    assert _users_of(db_session, school) == []


# --- R5-1 (Phase 5 re-audit, 15 Dec 2026): nothing open while hashing --------


def _transaction_at_first_hash(client, db_session, monkeypatch, tag, teachers=(), students=()):
    """Imports a workbook and records, at the first bcrypt hash, whether the
    request's session (shared with this test) is inside a transaction."""
    from passlib.hash import bcrypt

    seen = []
    real_checksum = bcrypt._calc_checksum

    def hashing(self, secret):
        if not seen:
            seen.append(db_session.in_transaction())
        return real_checksum(self, secret)

    school, _admin, _h, response = _import(
        client,
        db_session,
        tag,
        teachers=teachers,
        students=students,
        before=lambda: monkeypatch.setattr(bcrypt, "_calc_checksum", hashing),
    )
    assert response.status_code == 200, response.text
    assert seen, "no password was hashed"
    return seen[0]


def test_no_transaction_is_open_while_an_import_with_students_hashes(client, db_session, monkeypatch):
    """Fails on a7b312a (R5-1): after the commit, counting the new people
    read each student's class from the database, which opened a transaction
    that stayed open through all the hashing. A database that ends idle
    transactions would then end a large import part-way."""
    assert (
        _transaction_at_first_hash(
            client, db_session, monkeypatch, "P5R51A", students=[("Kiran P5R51A", 5, "A", 1), ("Lata P5R51A", 5, "B", 2)]
        )
        is False
    )


def test_no_transaction_is_open_while_a_teachers_only_import_hashes(client, db_session, monkeypatch):
    """(guard) A workbook with teachers only was already free of it."""
    assert (
        _transaction_at_first_hash(
            client,
            db_session,
            monkeypatch,
            "P5R51B",
            teachers=[("Mohan P5R51B", "mohan-p5r51b@example.com", "", "Mathematics", "5A", "")],
        )
        is False
    )
