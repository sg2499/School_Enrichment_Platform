"""Phase 3 Batch C (4 Dec 2026): #274 account codes, and A-023 one-at-a-time students.

#274: each school stores its own code prefix, unique on Krama. Codes Krama
makes use it (STU-KICS-0001); the setup workbook has an optional Code column
whose codes must begin with the school's own prefix, so the check can refuse
a code already used without telling anyone anything about another school.
The migration fills the prefix in for existing schools by the order they
were made: on production that is ABCP, KRAM, KICS (Krama ICSE) and MATH.

A-023: a student added one at a time on People is held to the workbook's
rules: a class Krama has, a section of 1 to 3 letters stored in capitals.
"""

import importlib.util
import io
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.models import School, Student, Teacher, User
from app.services import code_prefix
from tests.test_learning import _login, _make_super_admin
from tests.test_school_setup import _post, _student_login, _world, _xlsx

MIGRATION = Path(__file__).resolve().parent.parent / "alembic" / "versions" / "a3d7c5e9f214_add_school_code_prefix.py"


def _migration():
    spec = importlib.util.spec_from_file_location("migration_a3d7c5e9f214_t", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _admin(client, db, sx, prefix):
    school, admin, _course = _world(db, sx)
    school.code_prefix = prefix
    db.commit()
    return school, {**_login(client, admin.email), "x-auth-role": "ADMIN"}


def _sa(client, db, sx):
    sa = _make_super_admin(db, sx)
    return {**_login(client, sa.email), "x-auth-role": "SUPER_ADMIN"}


def _person(db, school, role, code, name):
    user = User(full_name=name, email=None, password_hash="x", role=role)
    db.add(user)
    db.flush()
    if role == "STUDENT":
        db.add(Student(user_id=user.id, school_id=school.id, student_code=code, class_name="5", section="A"))
    else:
        db.add(Teacher(user_id=user.id, school_id=school.id, teacher_code=code))
    db.commit()


def _problems(response) -> list[tuple[str, int, str]]:
    assert response.status_code == 200, response.text
    return [(p["sheet"], p["row"], p["message"]) for p in response.json()["problems"]]


# --- the prefixes: migration and allocation ---------------------------------------------------


def test_the_migration_gives_production_its_four_prefixes_in_the_order_the_schools_were_made():
    plan = _migration().planned_prefixes(
        [("m", "MathPath"), ("d", "Krama Demo School"), ("a", "ABC Public School"), ("i", "Krama ICSE")]
    )
    assert plan == {"m": "MATH", "d": "KRAM", "a": "ABCP", "i": "KICS"}


def test_every_backfilled_prefix_is_one_add_school_would_accept_and_none_repeats():
    names = ["X", "123", "456", "!!", "Stu", "TCH", "Krama", "Krama", "Krama", "Krama ICSE", "St. Mary's", "A B"]
    plan = _migration().planned_prefixes([(str(i), n) for i, n in enumerate(names)])
    prefixes = list(plan.values())
    assert len(set(prefixes)) == len(prefixes)
    for prefix in prefixes:
        assert code_prefix.prefix_problem(prefix) is None, prefix


def test_the_migration_and_the_app_choose_prefixes_the_same_way():
    migration = _migration()
    for name in ["Krama ICSE", "ABC Public School", "X", "", "Stu Academy", "Delhi Public School, R.K. Puram"]:
        ours = list(code_prefix.candidate_prefixes(name))
        theirs = list(migration.candidate_prefixes(name))
        assert ours == theirs, name


def test_a_school_without_a_prefix_is_given_one_before_its_first_code_never_its_name(client, db_session):
    """The old rule was the name's first letters, so two Krama schools shared
    KRAM. A school with no prefix is given a free one, not that."""
    db = db_session
    first = School(name="Prefixless Academy", board="CBSE", code_prefix="PREF")
    second = School(name="Prefixless Academy Two", board="CBSE")
    db.add_all([first, second])
    db.commit()
    given = code_prefix.ensure_prefix(db, second)
    db.commit()
    assert given != "PREF" and code_prefix.prefix_problem(given) is None
    assert second.code_prefix == given


def test_codes_krama_makes_count_across_schools_as_before(client, db_session):
    """(guard) Krama Demo School and Krama ICSE both hold STU-KRAM- numbers;
    the count is across every school, so a school's next code follows them."""
    db = db_session
    other = School(name="Counted Elsewhere", board="CBSE", code_prefix="CNTB")
    own = School(name="Counted Here", board="CBSE", code_prefix="CNTA")
    db.add_all([other, own])
    db.commit()
    for n in (1, 2, 5):
        _person(db, other, "STUDENT", f"STU-CNTA-000{n}", f"Elsewhere {n}")
    from app.api.routes_roster import _next_code

    assert _next_code(db, Student, Student.student_code, "STU", own) == "STU-CNTA-0004"


# --- the Code column ---------------------------------------------------------------------------


def test_typed_codes_are_stored_in_capitals_and_sign_in_and_blank_ones_use_the_prefix(client, db_session):
    db = db_session
    _school, headers = _admin(client, db, "C274A", "CPA")
    data = _xlsx(
        [("Typed Teacher", "", "", "", "5A", "cpa-t1")],
        [("Typed Child", 5, "A", 1, " cpa-0412 "), ("Blank Child", 5, "A", 2, "")],
    )
    assert _problems(_post(client, headers, "setup/check", data)) == []
    imported = _post(client, headers, "setup/import", data)
    assert imported.status_code == 200, imported.text
    slips = {s["fullName"]: s for s in imported.json()["created"]}
    assert slips["Typed Teacher"]["code"] == "CPA-T1"
    assert slips["Typed Child"]["code"] == "CPA-0412"
    assert slips["Blank Child"]["code"].startswith("STU-CPA-")
    assert db.query(Student).filter(Student.student_code == "CPA-0412").one()
    assert _student_login("cpa-0412", slips["Typed Child"]["initialPassword"]) == 200
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as other:
        teacher = other.post(
            "/api/auth/login",
            json={"identifier": "Cpa-T1", "password": slips["Typed Teacher"]["initialPassword"], "signInAs": "TEACHER"},
        )
    assert teacher.status_code == 200, teacher.text


def test_the_check_refuses_each_bad_code_with_its_own_sentence_and_writes_nothing(client, db_session):
    db = db_session
    school, headers = _admin(client, db, "C274B", "CPB")
    _person(db, school, "STUDENT", "CPB-0007", "Riya Sen")
    _person(db, school, "TEACHER", "CPB-T7", "Mohan Das")
    before = db.query(User).count()
    data = _xlsx(
        [("Dup Teacher", "", "", "", "5A", "CPB-DUP")],
        [
            ("Wrong Prefix", 5, "A", 1, "XYZ-1"),
            ("Krama Shape", 5, "A", 2, "STU-CPB-0009"),
            ("Bad Characters", 5, "A", 3, "CPB_1"),
            ("Too Long", 5, "A", 4, "CPB-" + "1" * 17),
            ("Taken By Student", 5, "A", 5, "cpb-0007"),
            ("Taken By Teacher", 5, "A", 6, "CPB-T7"),
            ("Dup Student", 5, "A", 7, "CPB-DUP"),
        ],
    )
    problems = _problems(_post(client, headers, "setup/check", data))
    by_row = {(sheet, row): message for sheet, row, message in problems}
    assert by_row[("Students", 2)].startswith("Codes at this school begin CPB-")
    assert by_row[("Students", 3)].startswith("Codes beginning STU- or TCH- are made by Krama")
    assert by_row[("Students", 4)].startswith("Code can have letters, digits and single hyphens only")
    assert by_row[("Students", 5)] == "Code can be at most 20 characters."
    assert by_row[("Students", 6)] == "The code CPB-0007 already belongs to Riya Sen at this school."
    assert by_row[("Students", 7)] == "The code CPB-T7 already belongs to Mohan Das at this school."
    assert by_row[("Students", 8)] == "The code CPB-DUP is also on the Teachers sheet, row 2. Each person needs their own."
    assert len(problems) == 7
    assert db.query(User).count() == before


def test_the_check_tells_nothing_about_another_schools_codes(client, db_session):
    db = db_session
    other = School(name="Someone Else's School", board="CBSE", code_prefix="OTHR")
    db.add(other)
    db.commit()
    _person(db, other, "STUDENT", "OTHR-1", "Not Yours")
    _school, headers = _admin(client, db, "C274C", "CPC")
    data = _xlsx([], [("One", 5, "A", 1, "OTHR-1"), ("Two", 5, "A", 2, "NONE-1")])
    (_s1, _r1, used), (_s2, _r2, unused) = _problems(_post(client, headers, "setup/check", data))
    assert used == unused  # a code another school holds reads exactly like one nobody holds


def test_a_workbook_without_a_code_column_imports_exactly_as_before(client, db_session):
    """(guard) The template people already hold has no Code column."""
    db = db_session
    _school, headers = _admin(client, db, "C274D", "CPD")
    wb = Workbook()
    for title, columns, rows in (
        ("Teachers", ["Full Name", "Email", "Mobile", "Subject", "Sections"], [("Old Teacher", "", "", "", "5A")]),
        ("Students", ["Full Name", "Class", "Section", "Roll Number"], [("Old Child", 5, "a", 1)]),
    ):
        ws = wb.create_sheet(title)
        ws.append(columns)
        for r in rows:
            ws.append(list(r))
    out = io.BytesIO()
    wb.save(out)
    imported = _post(client, headers, "setup/import", out.getvalue())
    assert imported.status_code == 200, imported.text
    codes = sorted(s["code"] for s in imported.json()["created"])
    assert codes[0].startswith("STU-CPD-") and codes[1].startswith("TCH-CPD-")


def test_uploading_the_same_file_again_is_clean_even_with_codes_copied_from_people(client, db_session):
    db = db_session
    _school, headers = _admin(client, db, "C274E", "CPE")
    first = _xlsx(
        [("Again Teacher", "again.t@example.com", "", "", "5A", "")],
        [("Again Child", 5, "A", 1, "CPE-0001"), ("Made Child", 5, "A", 2, "")],
    )
    made = _post(client, headers, "setup/import", first)
    assert made.status_code == 200, made.text
    codes = {s["fullName"]: s["code"] for s in made.json()["created"]}
    # The corrected file carries every code as People shows it, Krama's own included.
    again = _xlsx(
        [("Again Teacher", "again.t@example.com", "", "", "5A", codes["Again Teacher"])],
        [("Again Child", 5, "A", 1, "cpe-0001"), ("Made Child", 5, "A", 2, codes["Made Child"])],
    )
    checked = _post(client, headers, "setup/check", again)
    assert _problems(checked) == []
    assert (checked.json()["newTeachers"], checked.json()["newStudents"]) == (0, 0)


def test_a_code_cant_be_changed_by_the_workbook(client, db_session):
    db = db_session
    _school, headers = _admin(client, db, "C274F", "CPF")
    assert _post(client, headers, "setup/import", _xlsx([], [("Fixed Child", 5, "A", 1, "CPF-1")])).status_code == 200
    problems = _problems(_post(client, headers, "setup/check", _xlsx([], [("Fixed Child", 5, "A", 1, "CPF-2")])))
    assert problems == [
        (
            "Students",
            2,
            (
                "This person is already on Krama with the code CPF-1, and a code can't be changed here. "
                "Leave Code blank, or write CPF-1."
            ),
        )
    ]


def test_a_teachers_rows_must_agree_on_their_code(client, db_session):
    db = db_session
    _school, headers = _admin(client, db, "C274G", "CPG")
    data = _xlsx(
        [("Two Rows", "two.rows@example.com", "", "", "5A", "CPG-1"), ("Two Rows", "two.rows@example.com", "", "", "5B", "CPG-2")],
        [],
    )
    problems = _problems(_post(client, headers, "setup/check", data))
    assert problems == [
        ("Teachers", 3, "Two Rows's rows give two codes, CPG-1 and CPG-2. Give the same code on each of their rows, or on one row only.")
    ]
    same = _xlsx(
        [("Two Rows", "two.rows@example.com", "", "", "5A", "CPG-1"), ("Two Rows", "two.rows@example.com", "", "", "5B", "")],
        [],
    )
    assert _problems(_post(client, headers, "setup/check", same)) == []


def test_a_code_taken_between_the_check_and_the_import_is_a_sentence_not_a_server_error(client, db_session, monkeypatch):
    db = db_session
    _school, headers = _admin(client, db, "C274H", "CPH")
    from app.services import school_setup_service

    real_apply = school_setup_service.apply_plan

    def someone_else_first(db, plan, *, school, creator, **kw):
        # CPH-1 is given out after the plan was made, before its rows are written.
        user = User(full_name="Got There First", password_hash="x", role="STUDENT")
        db.add(user)
        db.flush()
        db.add(Student(user_id=user.id, school_id=school.id, student_code="CPH-1", class_name="5", section="A"))
        db.flush()
        return real_apply(db, plan, school=school, creator=creator, **kw)

    monkeypatch.setattr(school_setup_service, "apply_plan", someone_else_first)
    response = _post(client, headers, "setup/import", _xlsx([], [("Second", 5, "A", 1, "CPH-1")]))
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "SETUP_PERSON_CLASH"
    db.expire_all()
    assert db.query(User).filter(User.full_name.in_(["Second", "Got There First"])).count() == 0


def test_the_template_has_the_code_column_and_names_the_schools_prefix(client, db_session):
    from openpyxl import load_workbook

    db = db_session
    _school, headers = _admin(client, db, "C274I", "CPI")
    wb = load_workbook(io.BytesIO(client.get("/api/roster/setup-template", headers=headers).content))
    assert [c.value for c in wb["Teachers"][1]][:7] == ["Full Name", "Email", "Mobile", "Subject", "Sections", "Code", "Row Check"]
    assert [c.value for c in wb["Students"][1]][:6] == ["Full Name", "Class", "Section", "Roll Number", "Code", "Row Check"]
    assert "CPI-" in wb["Teachers"]["G3"].value and "CPI-" in wb["Students"]["F3"].value


# --- the Super Admin's prefix --------------------------------------------------------------


def _new_school(client, headers, name, prefix=None, email=None, db=None):
    body = {"name": name, "board": "CBSE", "city": "Pune", "adminFullName": "First Admin", "adminEmail": email or f"{name.split()[0].lower()}@example.com"}
    if prefix is not None:
        body["codePrefix"] = prefix
    if db is not None:
        # R4-2: adding a school issues its first admin's password, so the
        # Super Admin gives their own code. Refusals above it need none.
        from tests.own_code import signed_in_super_admins_code

        body["ownCode"] = signed_in_super_admins_code(client, db)
    return client.post("/api/schools-admin", headers=headers, json=body)


def test_add_school_takes_a_typed_prefix_or_chooses_one(client, db_session):
    from tests.test_learning import _get_or_create_board_course

    db = db_session
    _get_or_create_board_course(db, "C274J")
    db.commit()
    headers = _sa(client, db, "c274j")
    typed = _new_school(client, headers, "Typed Prefix School", " tpsx ", db=db)
    assert typed.status_code == 200, typed.text
    assert typed.json()["school"]["codePrefix"] == "TPSX"
    chosen = _new_school(client, headers, "Chosen Prefix School", db=db)
    assert chosen.status_code == 200, chosen.text
    assert code_prefix.prefix_problem(chosen.json()["school"]["codePrefix"]) is None


@pytest.mark.parametrize(
    ("prefix", "message"),
    [
        ("A", "The code prefix must be 2 to 6 letters"),
        ("AB1", "The code prefix must be 2 to 6 letters"),
        ("ABCDEFG", "The code prefix must be 2 to 6 letters"),
        ("stu", "STU begins the codes Krama makes itself"),
        ("TCH", "TCH begins the codes Krama makes itself"),
    ],
)
def test_add_school_refuses_a_prefix_that_cant_be_one(client, db_session, prefix, message):
    from tests.test_learning import _get_or_create_board_course

    db = db_session
    _get_or_create_board_course(db, f"C274K{prefix}")
    db.commit()
    headers = _sa(client, db, f"c274k{prefix.lower()}")
    response = _new_school(client, headers, f"Refused {prefix} School", prefix, email=f"refused-{prefix.lower()}@example.com")
    assert response.status_code == 422
    assert response.json()["detail"]["message"].startswith(message)
    assert db.query(School).filter(School.name == f"Refused {prefix} School").count() == 0


def test_a_prefix_is_one_schools_alone_even_after_it_is_given_up(client, db_session):
    from tests.test_learning import _get_or_create_board_course

    db = db_session
    _get_or_create_board_course(db, "C274L")
    holder = School(name="Holder School", board="CBSE", code_prefix="HOLD")
    gave_up = School(name="Renamed School", board="CBSE", code_prefix="NEWP")
    db.add_all([holder, gave_up])
    db.commit()
    _person(db, gave_up, "STUDENT", "STU-OLDP-0001", "Issued Under OLDP")
    headers = _sa(client, db, "c274l")
    taken = _new_school(client, headers, "Wants Hold School", "HOLD", email="wants-hold@example.com")
    assert taken.json()["detail"]["message"] == "Holder School already uses the code prefix HOLD. Choose another."
    used = _new_school(client, headers, "Wants Oldp School", "OLDP", email="wants-oldp@example.com")
    assert used.json()["detail"]["message"] == (
        "People at another school already have codes beginning OLDP, so it can't be used. Choose another."
    )


def test_changing_a_prefix_changes_new_codes_only(client, db_session):
    from tests.test_learning import _get_or_create_board_course

    db = db_session
    _get_or_create_board_course(db, "C274M")
    school = School(name="Changing Prefix School", board="CBSE", code_prefix="CHGA")
    db.add(school)
    db.commit()
    _person(db, school, "STUDENT", "STU-CHGA-0001", "Before The Change")
    headers = _sa(client, db, "c274m")
    changed = client.patch(f"/api/schools-admin/{school.id}", headers=headers, json={"codePrefix": "chgb"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["school"]["codePrefix"] == "CHGB"
    db.expire_all()
    assert db.query(Student).filter(Student.student_code == "STU-CHGA-0001").count() == 1
    from app.api.routes_roster import _next_code

    assert _next_code(db, Student, Student.student_code, "STU", db.get(School, school.id)) == "STU-CHGB-0001"
    blank = client.patch(f"/api/schools-admin/{school.id}", headers=headers, json={"codePrefix": " "})
    assert blank.status_code == 422
    assert blank.json()["detail"]["message"] == "Enter the school's code prefix: 2 to 6 letters, like KICS."


def test_two_saves_of_one_prefix_at_once_get_a_sentence_not_a_server_error(client, db_session, monkeypatch):
    from tests.test_learning import _get_or_create_board_course

    db = db_session
    _get_or_create_board_course(db, "C274N")
    first = School(name="Race One", board="CBSE", code_prefix="RACE")
    second = School(name="Race Two", board="CBSE", code_prefix="RACF")
    db.add_all([first, second])
    db.commit()
    headers = _sa(client, db, "c274n")
    # As if both saves had passed the check before either was written.
    monkeypatch.setattr(code_prefix, "prefix_taken_problem", lambda *a, **k: None)
    patched = client.patch(f"/api/schools-admin/{second.id}", headers=headers, json={"codePrefix": "RACE"})
    assert patched.status_code == 409, patched.text
    assert patched.json()["detail"]["message"].startswith("Another school was given the code prefix RACE a moment ago")
    created = _new_school(client, headers, "Race Three", "RACE", email="race-three@example.com", db=db)
    assert created.status_code == 409, created.text
    assert db.query(School).filter(School.name == "Race Three").count() == 0


# --- A-023: one student at a time --------------------------------------------------------------


def test_a_late_joiner_is_stored_as_the_workbook_stores_a_student(client, db_session):
    db = db_session
    school, headers = _admin(client, db, "C274O", "CPO")
    made = client.post(
        "/api/roster/people", headers=headers, json={"role": "STUDENT", "fullName": "Late Joiner", "className": "Class 5", "section": " a "}
    )
    assert made.status_code == 200, made.text
    assert made.json()["code"].startswith("STU-CPO-")
    student = db.query(Student).filter(Student.student_code == made.json()["code"]).one()
    assert (student.class_name, student.section) == ("5", "A")
    assert student.class_level_id is not None
    # The look-ups that set and report work compare class and section exactly.
    assert db.query(Student).filter(Student.school_id == school.id, Student.class_name == "5", Student.section == "A").count() == 1


@pytest.mark.parametrize(
    ("class_name", "section", "message"),
    [
        (None, "A", "Enter the student's class, like 5."),
        ("13", "A", "\"13\" isn't a class Krama has. Write the number, like 5."),
        ("5", None, "Enter the student's section letter, like A."),
        ("5", "A1", "\"A1\" isn't a section. Write its letter, like A."),
        ("5", "ABCD", "\"ABCD\" isn't a section. Write its letter, like A."),
    ],
)
def test_a_late_joiner_with_no_class_or_a_wrong_one_is_refused(client, db_session, class_name, section, message):
    db = db_session
    _school, headers = _admin(client, db, f"C274P{(class_name or 'X')}{(section or 'X')}", None)
    before = db.query(User).count()
    body = {"role": "STUDENT", "fullName": "Refused Joiner", "className": class_name, "section": section}
    response = client.post("/api/roster/people", headers=headers, json=body)
    assert response.status_code == 422
    assert response.json()["detail"]["message"] == message
    assert db.query(User).count() == before


def test_a_typed_code_never_shadows_another_account_at_sign_in():
    """A typed code can't hold an @ or be all digits, so neither an email nor a
    phone number can be one."""
    for code in ("CPQ-a@b.in", "9876543210", "CPQ-98765@"):
        assert code_prefix.code_problem(code_prefix.normalise_code(code), "CPQ") is not None
