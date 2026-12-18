"""Phase 6 Batch 3a (18 Dec 2026): roster rules shared by the import and the screens.

#294: the School Setup import gives a teacher a class through the same checks
as Assign (teacher_assignment_service.add_assignment). The one rule the
import skipped -- a new teacher can't start before the class's previous
teacher finished -- is now a problem row at the check, so it never surfaces
only at import.

NEW-P6-2: the import's sentence for a deactivated teacher names Teachers &
Students, where School Setup lists them, not the old People page.

#291: a child added mid-year, by the import or by Add One Person, is given
their section's practice by the move rule's own test (person_edit_service):
set for the whole section, published, still due (today or later). Not
overdue practice, not practice set for chosen children, not self-practice,
not another section's.
"""

from datetime import date, timedelta

from app.models import AuditLog, Student, User
from app.models.curriculum import ClassLevel
from app.models.learning import Assignment, AssignmentTarget
from app.services import learning_service
from app.models.teacher_assignment import TeacherSectionAssignment
from app.services.teacher_assignment_service import today_in_india
from tests.test_learning import _make_teacher, _published_single_activity
from tests.test_p4b2_edit_person import _admin, _events, _kid, _set, _targeted
from tests.test_school_setup import _post, _world, _xlsx

import tests.test_learning as _tl

for _n, _s in enumerate([f"p6b3a{i}" for i in range(25)], start=331):  # 331-355: unused elsewhere
    _tl._CHAPTER_NUM[_s] = _n


def _body(response):
    return response.json()["detail"]


# --- #294: the import applies the previous teacher's end date ---------------------------------


def _ended_in_future(db, school, course, teacher, *, section="A"):
    """A class row from before Phase 4: started in the past, ended on a later
    date. Nothing written today makes one, but such rows can exist."""
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").one()
    today = today_in_india()
    row = TeacherSectionAssignment(
        school_id=school.id, teacher_id=teacher.id, class_level_id=level.id, section=section,
        board_course_id=course.id, start_date=today - timedelta(days=30), end_date=today + timedelta(days=5),
    )
    db.add(row)
    db.commit()
    return today + timedelta(days=5)


def _day(value: date) -> str:
    return f"{value.day} {value.strftime('%b %Y')}"


def test_the_check_refuses_a_class_its_previous_teacher_held_until_a_later_date(client, db_session):
    db = db_session
    school, admin, course = _world(db, "B3A1")
    earlier = _make_teacher(db, school, "b3a1-old")
    until = _ended_in_future(db, school, course, earlier)
    headers = _admin(client, admin)
    workbook = _xlsx(teachers=[("Nisha Verma", "nisha.b3a1@example.com", "", "", "5A")])

    checked = _post(client, headers, "setup/check", workbook)

    assert checked.status_code == 200, checked.text
    assert [p["message"] for p in checked.json()["problems"]] == [
        f"5A Mathematics was taught by its previous teacher until {_day(until)}, so a new teacher can be given it "
        "from that date. Take this row out, and import it again on or after that date."
    ]
    imported = _post(client, headers, "setup/import", workbook)
    assert imported.status_code == 422 and _body(imported)["code"] == "SETUP_HAS_PROBLEMS"
    db.expire_all()
    assert db.query(User).filter(User.email == "nisha.b3a1@example.com").first() is None


def test_a_class_that_ended_on_its_own_start_day_holds_no_one_back(client, db_session):
    """(guard) As Assign: a class that never began gave no one anything to read."""
    db = db_session
    school, admin, course = _world(db, "B3A2")
    earlier = _make_teacher(db, school, "b3a2-old")
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").one()
    later = today_in_india() + timedelta(days=3)
    db.add(TeacherSectionAssignment(
        school_id=school.id, teacher_id=earlier.id, class_level_id=level.id, section="A",
        board_course_id=course.id, start_date=later, end_date=later,
    ))
    db.commit()

    imported = _post(client, _admin(client, admin), "setup/import",
                     _xlsx(teachers=[("Ravi Menon", "ravi.b3a2@example.com", "", "", "5A")]))

    assert imported.status_code == 200, imported.text
    assert imported.json()["newSectionsTaught"] == 1


# --- NEW-P6-2 -----------------------------------------------------------------------------------


def test_the_deactivated_teacher_sentence_names_teachers_and_students(client, db_session):
    db = db_session
    school, admin, course = _world(db, "B3A3")
    gone = _make_teacher(db, school, "B3A3")
    gone.is_active = False
    db.commit()

    checked = _post(client, _admin(client, admin), "setup/check",
                    _xlsx(teachers=[("Teacher B3A3", gone.user.email, "", "", "5A")]))

    assert [p["message"] for p in checked.json()["problems"]] == [
        "Teacher B3A3's account is deactivated, so they can't be given 5A Mathematics. Reactivate them under "
        "Teachers & Students first, or take this row out."
    ]


# --- #291: a child added mid-year gets the section's open practice -----------------------------


def _section_world(db, sx, n=0):
    """5A with two children already on Krama, and one of each kind of set:
    open for the whole section, overdue, set for one chosen child, no due
    date, self-practice, and 5B's open set."""
    school, admin, course = _world(db, sx)
    first = _kid(db, school, f"{sx}-a1", section="A", roll="1")
    _kid(db, school, f"{sx}-a2", section="A", roll="2")
    _kid(db, school, f"{sx}-b1", section="B", roll="1")
    today = today_in_india()
    soon, past = (today + timedelta(days=4)).isoformat(), (today - timedelta(days=1)).isoformat()
    acts = [_published_single_activity(db, f"p6b3a{n + i}") for i in range(6)]
    sets = {
        "open": _set(db, school, acts[0], "A", due=soon),
        "overdue": _set(db, school, acts[1], "A", due=past),
        "chosen": _set(db, school, acts[2], "A", students=[first.id], due=soon),
        "undated": _set(db, school, acts[3], "A", due=None),
        "otherSection": _set(db, school, acts[4], "B", due=soon),
    }
    self_practice = _set(db, school, acts[5], "A", due=soon)
    self_practice.reason = "SELF_PRACTICE"
    db.commit()
    sets["self"] = self_practice
    return school, admin, sets


def _new_child(db, name):
    return db.query(Student).join(User, User.id == Student.user_id).filter(User.full_name == name).one()


def test_children_imported_into_a_section_get_its_open_whole_section_practice(client, db_session):
    db = db_session
    school, admin, sets = _section_world(db, "B3A4", n=0)
    workbook = _xlsx(students=[
        ("Child B3A4-a1", 5, "A", 1),  # already on Krama: left as they are
        ("Ishaan Bose", 5, "A", 3),
        ("Tara Das", 5, "A", 4),
    ])

    imported = _post(client, _admin(client, admin), "setup/import", workbook)

    assert imported.status_code == 200, imported.text
    assert imported.json().get("practiceGiven") == {"students": 2, "sets": 1}
    db.expire_all()
    for name in ("Ishaan Bose", "Tara Das"):
        child = _new_child(db, name)
        given = {t.assignment_id for t in db.query(AssignmentTarget).filter_by(student_id=child.id)}
        assert given == {sets["open"].id}, name
    [row] = _events(db, "roster.school_setup_import", admin.id)
    assert row.details["practiceGiven"] == {"students": 2, "sets": 1}


def test_children_imported_into_a_section_with_no_open_practice_get_none(client, db_session):
    """(guard) A section with nothing set (5C here), and nothing else changes."""
    db = db_session
    school, admin, sets = _section_world(db, "B3A5", n=6)

    imported = _post(client, _admin(client, admin), "setup/import", _xlsx(students=[("Kavya Nair", 5, "C", 1)]))

    assert imported.status_code == 200, imported.text
    assert imported.json().get("practiceGiven", {"students": 0, "sets": 0}) == {"students": 0, "sets": 0}
    db.expire_all()
    child = _new_child(db, "Kavya Nair")
    assert db.query(AssignmentTarget).filter_by(student_id=child.id).count() == 0


def test_a_child_added_one_at_a_time_gets_the_sections_open_practice(client, db_session):
    db = db_session
    school, admin, sets = _section_world(db, "B3A6", n=12)

    created = client.post(
        "/api/roster/people",
        json={"role": "STUDENT", "fullName": "Arjun Pillai", "className": "5", "section": "a"},
        headers=_admin(client, admin),
    )

    assert created.status_code == 200, created.text
    assert created.json().get("practiceAdded") == 1
    # The Add card names the section: "1 practice set still due in 5A ...".
    assert (created.json()["className"], created.json()["section"]) == ("5", "A")
    db.expire_all()
    child = db.get(Student, db.query(Student.id).filter(Student.user_id == created.json()["id"]).scalar())
    assert _targeted(db, sets["open"], child) is not None
    for kind in ("overdue", "chosen", "undated", "otherSection", "self"):
        assert _targeted(db, sets[kind], child) is None, kind
    [row] = [e for e in _events(db, "roster.person_created", admin.id) if e.details.get("createdUserId") == child.user_id]
    assert row.details["practiceAdded"] == 1


def test_a_teacher_added_one_at_a_time_is_given_no_practice(client, db_session):
    """(guard) Only a student is given practice."""
    db = db_session
    school, admin, _sets = _section_world(db, "B3A7", n=18)
    created = client.post(
        "/api/roster/people",
        json={"role": "TEACHER", "fullName": "Deepa Kulkarni", "email": "deepa.b3a7@example.com"},
        headers=_admin(client, admin),
    )
    assert created.status_code == 200, created.text
    assert "practiceAdded" not in created.json()


# --- #294: no refusal of add_assignment escapes the import as a raw error -----------------------


def test_any_other_refusal_at_import_gets_a_sentence_an_audit_row_and_imports_nothing(client, db_session, monkeypatch):
    """(guard) The plan made under the lock checks the same rules, so this
    can't happen; if it ever does, the admin is told in words, never a 500."""
    from app.services import teacher_assignment_service as tas

    db = db_session
    school, admin, _course = _world(db, "B3A8")

    def refuse(*_args, **_kwargs):
        raise tas.TeacherInactive()

    monkeypatch.setattr(tas, "add_assignment", refuse)
    response = _post(client, _admin(client, admin), "setup/import",
                     _xlsx(teachers=[("Sunita Joshi", "sunita.b3a8@example.com", "", "", "5A")],
                           students=[("Rohan Mehta", 5, "A", 1)]))

    assert response.status_code == 409, response.text
    assert _body(response) == {
        **_body(response),
        "code": "SETUP_CLASS_REFUSED",
        "message": "5A Mathematics can't be given to its teacher just now, so nothing was imported. "
                   "Check the workbook again.",
    }
    rows = [e for e in _events(db, "roster.school_setup_import_refused", admin.id) if e.details.get("reason") == "classRefused"]
    assert len(rows) == 1
    db.expire_all()
    assert db.query(User).filter(User.email == "sunita.b3a8@example.com").first() is None
    assert db.query(User).filter(User.full_name == "Rohan Mehta").first() is None


def test_a_clash_at_the_flush_during_import_is_still_section_taken(client, db_session, monkeypatch):
    """(guard) Another request opened the section after the look-up: the
    one-teacher index refuses the row, and the import says so and makes nothing."""
    from app.services import teacher_assignment_service as tas

    db = db_session
    school, admin, course = _world(db, "B3A9")
    holder = _make_teacher(db, school, "b3a9-holder")
    from app.services import school_setup_service as setup

    real_make_plan = setup.make_plan

    calls = []
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").one()

    def plan_then_lose_5a(db_, school_, *args, **kwargs):
        plan = real_make_plan(db_, school_, *args, **kwargs)
        calls.append(1)
        if len(calls) == 2:  # the plan made under the school lock
            db_.add(TeacherSectionAssignment(
                school_id=school.id, teacher_id=holder.id, class_level_id=level.id, section="A",
                board_course_id=course.id, start_date=today_in_india(),
            ))
            db_.flush()
        return plan

    monkeypatch.setattr(setup, "make_plan", plan_then_lose_5a)
    monkeypatch.setattr(tas, "_active_assignment", lambda *a, **k: None)  # the other request won the look-up
    response = _post(client, _admin(client, admin), "setup/import",
                     _xlsx(teachers=[("Farah Ali", "farah.b3a9@example.com", "", "", "5A")]))

    assert response.status_code == 409, response.text
    assert _body(response)["code"] == "SECTION_ALREADY_ASSIGNED"
    assert _body(response)["message"].startswith("5A Mathematics was given to another teacher while this workbook")
    assert len(calls) == 2
    db.expire_all()
    assert db.query(User).filter(User.email == "farah.b3a9@example.com").first() is None


def test_a_set_repeated_for_the_whole_section_is_given_as_the_section_holds_it(client, db_session):
    """(guard) The same practice can be set twice for a whole section (a
    repeat is not held back by the duplicate rule). A child moved in, and a
    child added, get every copy the section holds, as a move always has."""
    from tests.test_p4b2_edit_person import _assigner_id, _patch

    db = db_session
    school, admin, _course = _world(db, "B3A10")
    mover = _kid(db, school, "B3A10-b1", section="B")
    _kid(db, school, "B3A10-a1", section="A")
    activity = _published_single_activity(db, "p6b3a24")
    due = (today_in_india() + timedelta(days=4)).isoformat()
    copies = [
        learning_service.create_assignment(
            db, school=school, learning_activity=activity, assigned_by_user_id=_assigner_id(db, school),
            class_name="5", section="A", student_ids=None, due_date=due, reason=reason, section_scope=None,
        )
        for reason in ("TEACHER_SELECTED", "LOW_ACCURACY")
    ]
    headers = _admin(client, admin)

    moved = _patch(client, headers, mover.user_id, section="A")
    created = client.post("/api/roster/people", json={"role": "STUDENT", "fullName": "Neel Rao", "className": "5",
                                                       "section": "A"}, headers=headers)

    assert moved.status_code == 200 and moved.json()["moved"]["practiceAdded"] == 2, moved.text
    assert created.status_code == 200 and created.json()["practiceAdded"] == 2, created.text
    db.expire_all()
    newcomer = _new_child(db, "Neel Rao")
    for copy in copies:
        assert _targeted(db, copy, mover) is not None and _targeted(db, copy, newcomer) is not None
