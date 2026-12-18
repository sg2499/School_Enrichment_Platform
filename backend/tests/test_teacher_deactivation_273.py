"""#273 and #275 (Phase 3 Group 2, 2 Dec 2026).

#273: deactivating a teacher left their classes assigned to them, so the
sections froze -- nobody could be given them and nobody could act on them.
#275: nothing in the database stopped one section and subject from having
two current teachers.

Shailesh's decisions:
  * D3: deactivating a teacher who still teaches asks first, listing the
    classes; on confirmation the classes end that day, with the deactivation;
  * D4: reactivating does not give the classes back;
  * D5: a read-only report is run on production before the index ships.

From the advisor at PLAN: the waiting-marks count is scoped to the
teacher's own school (class levels and courses are shared by every school on
a board); only the insert sits inside the savepoint that turns a unique
violation into the plain sentence; the index is on the section as stored.
"""
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import (
    Assignment,
    AssignmentTarget,
    Attempt,
    AuditLog,
    ClassLevel,
    Evaluation,
    LearningActivity,
    Teacher,
    TeacherSectionAssignment,
    User,
)
from app.services import school_setup_service as setup
from app.services import teacher_assignment_service as tas
from tests.test_learning import (
    _assign_teacher_section,
    _get_or_create_board_course,
    _login,
    _make_chapter_with_skills,
    _make_school,
    _make_school_admin,
    _make_sectioned_student,
    _make_teacher,
)
from tests.test_school_setup import _post, _world, _xlsx

IST = timezone(timedelta(hours=5, minutes=30))


def _body(response) -> dict:
    detail = dict(response.json()["detail"])
    detail.pop("requestId", None)
    return detail


def _open_rows(db, teacher):
    db.expire_all()
    return (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.teacher_id == teacher.id, TeacherSectionAssignment.end_date.is_(None))
        .all()
    )


def _teacher_of_two(db, sx):
    """A school whose teacher holds 5A and 5B Mathematics, and its admin."""
    school = _make_school(db, sx)
    course, _d, _v = _get_or_create_board_course(db, sx)
    teacher = _make_teacher(db, school, sx)
    _assign_teacher_section(db, teacher, course.id, "A")
    _assign_teacher_section(db, teacher, course.id, "B")
    admin = _make_school_admin(db, school, sx)
    return school, course, teacher, admin


def _status(client, headers, teacher_or_user, **body):
    user_id = teacher_or_user.user_id if isinstance(teacher_or_user, Teacher) else teacher_or_user.id
    return client.patch(f"/api/roster/people/{user_id}/status", json=body, headers=headers)


# --- #273: deactivating a teacher who teaches ------------------------------------------------


def test_deactivating_a_teacher_who_teaches_asks_first_and_changes_nothing(client, db_session):
    school, course, teacher, admin = _teacher_of_two(db_session, "DA1")
    headers = _login(client, admin.email)

    response = _status(client, headers, teacher, isActive=False)

    assert response.status_code == 409, response.text
    body = _body(response)
    assert body["code"] == "TEACHER_HOLDS_SECTIONS"
    assert body["message"] == (
        "Teacher DA1 still teaches 2 classes. Deactivating them ends those classes today, and each is left "
        "with no teacher until you assign one."
    )
    assert body["details"]["sections"] == [
        {"id": s["id"], "label": label, "waitingPractice": 0, "waitingPapers": 0, "withoutTeacher": 0}
        for s, label in zip(body["details"]["sections"], ["5A Mathematics", "5B Mathematics"])
    ]
    db_session.expire_all()
    assert db_session.get(Teacher, teacher.id).is_active is True
    assert db_session.get(User, teacher.user_id).is_active is True
    assert len(_open_rows(db_session, teacher)) == 2


def test_confirming_ends_the_classes_today_and_deactivates_together(client, db_session):
    school, course, teacher, admin = _teacher_of_two(db_session, "DA2")
    headers = _login(client, admin.email)
    ids = [s["id"] for s in _body(_status(client, headers, teacher, isActive=False))["details"]["sections"]]

    response = _status(client, headers, teacher, isActive=False, endSections=ids)

    assert response.status_code == 200, response.text
    assert response.json()["endedSections"] == ["5A Mathematics", "5B Mathematics"]
    db_session.expire_all()
    assert db_session.get(Teacher, teacher.id).is_active is False
    assert _open_rows(db_session, teacher) == []
    today = datetime.now(IST).date()
    ended = db_session.query(TeacherSectionAssignment).filter(TeacherSectionAssignment.teacher_id == teacher.id).all()
    assert {r.end_date for r in ended} == {today}
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    assert not tas.teacher_may_currently_act_on(
        db_session, teacher_id=teacher.id, class_level_id=level.id, section="A", board_course_id=course.id
    )
    (audit,) = (
        db_session.query(AuditLog)
        .filter(AuditLog.user_id == admin.id, AuditLog.event_type == "roster.person_status_changed")
        .all()
    )
    details = json.loads(audit.event_data_json)
    assert [s["label"] for s in details["endedSections"]] == ["5A Mathematics", "5B Mathematics"]
    assert sorted(s["id"] for s in details["endedSections"]) == sorted(ids)

    # The section can now be given to someone else, through the API ...
    newcomer = _make_teacher(db_session, school, "DA2-new")
    given = client.post(
        "/api/teacher-assignments",
        json={"teacherId": newcomer.id, "classLevelId": level.id, "section": "A", "boardCourseId": course.id,
              "startDate": today.isoformat()},
        headers=headers,
    )
    assert given.status_code == 200, given.text


def test_after_ending_a_workbook_can_give_the_class_to_a_new_teacher(client, db_session):
    school, admin, course = _world(db_session, "DA3")
    old = _make_teacher(db_session, school, "DA3-old")
    _assign_teacher_section(db_session, old, course.id, "A")
    headers = _login(client, admin.email)
    ids = [s["id"] for s in _body(_status(client, headers, old, isActive=False))["details"]["sections"]]
    assert _status(client, headers, old, isActive=False, endSections=ids).status_code == 200

    imported = _post(client, headers, "setup/import", _xlsx(teachers=[("Nisha Menon", "nisha.da3@example.com", "", "", "5A")]))

    assert imported.status_code == 200, imported.text
    assert imported.json()["newSectionsTaught"] == 1


def test_a_class_added_between_the_two_clicks_is_never_ended_unseen(client, db_session):
    school, course, teacher, admin = _teacher_of_two(db_session, "DA4")
    headers = _login(client, admin.email)
    seen = [s["id"] for s in _body(_status(client, headers, teacher, isActive=False))["details"]["sections"]]
    _assign_teacher_section(db_session, teacher, course.id, "C")

    response = _status(client, headers, teacher, isActive=False, endSections=seen)

    assert response.status_code == 409
    assert [s["label"] for s in _body(response)["details"]["sections"]] == [
        "5A Mathematics", "5B Mathematics", "5C Mathematics",
    ]
    assert len(_open_rows(db_session, teacher)) == 3
    db_session.expire_all()
    assert db_session.get(Teacher, teacher.id).is_active is True


def test_reactivating_does_not_give_the_classes_back(client, db_session):
    school, course, teacher, admin = _teacher_of_two(db_session, "DA5")
    headers = _login(client, admin.email)
    ids = [s["id"] for s in _body(_status(client, headers, teacher, isActive=False))["details"]["sections"]]
    assert _status(client, headers, teacher, isActive=False, endSections=ids).status_code == 200

    back = _status(client, headers, teacher, isActive=True)

    assert back.status_code == 200, back.text
    db_session.expire_all()
    assert db_session.get(Teacher, teacher.id).is_active is True
    assert _open_rows(db_session, teacher) == []


def test_a_teacher_deactivated_before_this_rule_is_tidied_the_same_way(client, db_session):
    school, course, teacher, admin = _teacher_of_two(db_session, "DA6")
    teacher.is_active = False
    db_session.get(User, teacher.user_id).is_active = False
    db_session.commit()
    headers = _login(client, admin.email)

    asked = _status(client, headers, teacher, isActive=False)
    assert asked.status_code == 409
    ids = [s["id"] for s in _body(asked)["details"]["sections"]]
    assert _status(client, headers, teacher, isActive=False, endSections=ids).status_code == 200
    assert _open_rows(db_session, teacher) == []


def test_unchanged_for_a_teacher_with_no_classes_and_for_a_student(client, db_session):
    """(guard)"""
    school = _make_school(db_session, "DA7")
    teacher = _make_teacher(db_session, school, "DA7")
    student = _make_sectioned_student(db_session, school, "DA7", class_name="5", section="A")
    admin = _make_school_admin(db_session, school, "DA7")
    headers = _login(client, admin.email)

    for user_id in (teacher.user_id, student.user_id):
        response = client.patch(f"/api/roster/people/{user_id}/status", json={"isActive": False}, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["endedSections"] == []


def test_a_class_whose_start_is_still_ahead_ends_on_its_start(db_session):
    school = _make_school(db_session, "DA8")
    course, _d, _v = _get_or_create_board_course(db_session, "DA8")
    teacher = _make_teacher(db_session, school, "DA8")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    later = date(2026, 12, 10)
    # Assigning now refuses a future start (Phase 4, #278), but rows made before that rule can
    # still start ahead of today, so this one is written directly.
    row = TeacherSectionAssignment(
        school_id=school.id, teacher_id=teacher.id, class_level_id=level.id, section="A",
        board_course_id=course.id, start_date=later,
    )
    db_session.add(row)
    db_session.commit()

    tas.end_assignments_for_teacher(db_session, teacher=teacher, assignment_ids={row.id}, today=date(2026, 12, 2))

    assert row.end_date == later


# --- the waiting-marks count, school by school ------------------------------------------------


def _pending_practice(db, school, course, level, section, sx):
    chapter, _lessons = _make_chapter_with_skills(db, sx, n_skills=1)
    activity = LearningActivity(chapter_id=chapter.id, activity_type="CORE_PRACTICE", title=f"Set {sx}", status="PUBLISHED")
    db.add(activity)
    db.flush()
    student = _make_sectioned_student(db, school, f"{sx}-kid", class_name="5", section=section)
    assignment = Assignment(
        school_id=school.id, learning_activity_id=activity.id, class_level_id=level.id, section=section,
        board_course_id=course.id,
    )
    db.add(assignment)
    db.flush()
    target = AssignmentTarget(assignment_id=assignment.id, student_id=student.id)
    db.add(target)
    db.flush()
    attempt = Attempt(assignment_target_id=target.id)
    db.add(attempt)
    db.flush()
    db.add(Evaluation(attempt_id=attempt.id, review_status="PENDING_REVIEW"))
    db.commit()


def test_waiting_marks_count_only_this_schools_children(db_session):
    school, course, teacher, _admin = _teacher_of_two(db_session, "DA9")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    _pending_practice(db_session, school, course, level, "A", "DA9a")
    other = _make_school(db_session, "DA9-other")
    other_teacher = _make_teacher(db_session, other, "DA9-other")
    _assign_teacher_section(db_session, other_teacher, course.id, "A")
    _pending_practice(db_session, other, course, level, "A", "DA9b")
    _pending_practice(db_session, other, course, level, "A", "DA9c")

    sections = tas.open_sections_for_teacher(db_session, teacher)

    assert [(s["label"], s["waitingPractice"], s["waitingPapers"]) for s in sections] == [
        ("5A Mathematics", 1, 0), ("5B Mathematics", 0, 0),
    ]
    assert [s["waitingPractice"] for s in tas.open_sections_for_teacher(db_session, other_teacher)] == [2]


def test_waiting_marks_count_a_handed_in_written_mock_answer(db_session):
    from app.models.papers import QuestionPattern
    from tests import test_mock_sittings as ms

    db = db_session
    w = ms._world(db, "DA10", students=1)
    for p in db.query(QuestionPattern).filter(QuestionPattern.board_course_id == w["chapter"].board_course_id,
                                              QuestionPattern.marks == 3):
        spec = json.loads(p.spec_json)
        keep = {k: spec[k] for k in ("code", "chapter", "skill", "difficulty", "competency") if k in spec}
        p.spec_json, p.question_type = json.dumps({**keep, **ms.WRITTEN}), "Constructed Response"
    db.commit()
    paper, _viewer = ms._paper(db, w, ms.SMALL)
    (kid,) = w["students"]
    view = ms.sit.start(db, kid, paper.id, now=ms.T1)
    writing = ms.T1 + timedelta(minutes=6)
    (part,) = view["sections"][1]["places"][0]["halves"][0]["parts"]
    ms.sit.save_answer(db, kid, paper.id, part["id"], "Working.", now=writing)
    ms.sit.submit(db, kid, paper.id, now=writing + timedelta(minutes=1))
    db.commit()

    (section,) = tas.open_sections_for_teacher(db, w["teacher"])

    assert (section["waitingPractice"], section["waitingPapers"]) == (0, 1)


# --- #275: one current teacher per section and subject ---------------------------------------


def _row(school, teacher, level, course, section="A", end=None):
    return TeacherSectionAssignment(
        school_id=school.id, teacher_id=teacher.id, class_level_id=level.id, section=section,
        board_course_id=course.id, start_date=date(2026, 4, 1), end_date=end,
    )


def test_the_database_refuses_a_second_current_teacher(db_session):
    school = _make_school(db_session, "IX1")
    course, _d, _v = _get_or_create_board_course(db_session, "IX1")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    first, second = _make_teacher(db_session, school, "IX1a"), _make_teacher(db_session, school, "IX1b")
    db_session.add(_row(school, first, level, course))
    db_session.commit()

    db_session.add(_row(school, second, level, course))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_ended_rows_do_not_count(db_session):
    """(guard)"""
    school = _make_school(db_session, "IX2")
    course, _d, _v = _get_or_create_board_course(db_session, "IX2")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    a, b, c = (_make_teacher(db_session, school, f"IX2{x}") for x in "abc")
    db_session.add_all([
        _row(school, a, level, course, end=date(2026, 6, 1)),
        _row(school, b, level, course, end=date(2026, 8, 1)),
        _row(school, c, level, course),
    ])
    db_session.commit()


def test_transfer_still_works_with_the_index(db_session):
    """(guard) The old row's end date must reach the database before the
    new row; on Postgres this fails if the flush in transfer_teacher goes
    and the unit of work writes the insert first."""
    school = _make_school(db_session, "IX3")
    course, _d, _v = _get_or_create_board_course(db_session, "IX3")
    outgoing, incoming = _make_teacher(db_session, school, "IX3a"), _make_teacher(db_session, school, "IX3b")
    row = _assign_teacher_section(db_session, outgoing, course.id, "A")

    tas.transfer_teacher(db_session, assignment=row, new_teacher_id=incoming.id,
                         transfer_date=datetime.now(timezone.utc).date(), admin_user_id=None)
    db_session.commit()

    assert [r.teacher_id for r in _open_rows(db_session, incoming)] == [incoming.id]
    assert _open_rows(db_session, outgoing) == []


def test_a_made_up_school_still_gets_the_not_found_sentence(client, db_session):
    """(guard on the API's answer) The school lock taken in assign must not
    turn a Super Admin's made-up school id into a server error."""
    from tests.test_learning import _make_super_admin

    school = _make_school(db_session, "IX9")
    course, _d, _v = _get_or_create_board_course(db_session, "IX9")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    teacher = _make_teacher(db_session, school, "IX9")
    sa = _make_super_admin(db_session, "IX9")
    headers = _login(client, sa.email)

    response = client.post(
        "/api/teacher-assignments",
        json={"schoolId": "no-such-school", "teacherId": teacher.id, "classLevelId": level.id, "section": "A",
              "boardCourseId": course.id, "startDate": "2026-04-01"},
        headers=headers,
    )

    assert response.status_code == 404, response.text
    # Since A-022 (2 Dec 2026) the school is checked before the teacher.
    assert _body(response)["message"] == "That school couldn't be found."


def test_a_second_transfer_of_one_class_is_told_it_has_ended(db_session):
    """Transfer runs under the school lock and re-reads the class, so a
    second transfer of the same class meets "already ended", not the index."""
    school = _make_school(db_session, "IX10")
    course, _d, _v = _get_or_create_board_course(db_session, "IX10")
    a, b, c = (_make_teacher(db_session, school, f"IX10{x}") for x in "abc")
    row = _assign_teacher_section(db_session, a, course.id, "A")
    stale = db_session.get(TeacherSectionAssignment, row.id)
    today = datetime.now(timezone.utc).date()
    tas.transfer_teacher(db_session, assignment=row, new_teacher_id=b.id, transfer_date=today, admin_user_id=None)
    db_session.commit()
    # Another request still holding the row as it was before the first transfer.
    db_session.expire_all()
    stale.end_date = None  # in memory only, as a stale copy would be

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        tas.transfer_teacher(db_session, assignment=stale, new_teacher_id=c.id, transfer_date=today, admin_user_id=None)
    assert err.value.detail["code"] == "ASSIGNMENT_ALREADY_ENDED"
    db_session.rollback()


def test_a_lower_case_section_is_the_same_section(client, db_session):
    school = _make_school(db_session, "IX4")
    course, _d, _v = _get_or_create_board_course(db_session, "IX4")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    first, second = _make_teacher(db_session, school, "IX4a"), _make_teacher(db_session, school, "IX4b")
    _assign_teacher_section(db_session, first, course.id, "A")
    admin = _make_school_admin(db_session, school, "IX4")
    headers = _login(client, admin.email)

    response = client.post(
        "/api/teacher-assignments",
        json={"teacherId": second.id, "classLevelId": level.id, "section": " a ", "boardCourseId": course.id,
              "startDate": "2026-04-01"},
        headers=headers,
    )

    assert response.status_code == 409
    assert _body(response)["code"] == "SECTION_ALREADY_ASSIGNED"
    assert len(db_session.query(TeacherSectionAssignment).filter(TeacherSectionAssignment.school_id == school.id).all()) == 1


def test_a_new_section_is_stored_upper_case(db_session):
    school = _make_school(db_session, "IX5")
    course, _d, _v = _get_or_create_board_course(db_session, "IX5")
    teacher = _make_teacher(db_session, school, "IX5")

    assert _assign_teacher_section(db_session, teacher, course.id, " b ").section == "B"


def test_a_race_past_the_look_up_gets_the_plain_sentence_not_a_500(client, db_session, monkeypatch):
    school = _make_school(db_session, "IX6")
    course, _d, _v = _get_or_create_board_course(db_session, "IX6")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    first, second = _make_teacher(db_session, school, "IX6a"), _make_teacher(db_session, school, "IX6b")
    _assign_teacher_section(db_session, first, course.id, "A")
    admin = _make_school_admin(db_session, school, "IX6")
    headers = _login(client, admin.email)
    monkeypatch.setattr(tas, "_active_assignment", lambda *a, **k: None)  # the other request won the look-up

    response = client.post(
        "/api/teacher-assignments",
        json={"teacherId": second.id, "classLevelId": level.id, "section": "A", "boardCourseId": course.id,
              "startDate": "2026-04-01"},
        headers=headers,
    )

    assert response.status_code == 409, response.text
    assert _body(response)["code"] == "SECTION_ALREADY_ASSIGNED"
    assert _body(response)["message"] == tas.SECTION_TAKEN_MESSAGE


def test_an_import_racing_another_assignment_gets_a_sentence_and_imports_nothing(client, db_session, monkeypatch):
    school, admin, course = _world(db_session, "IX7")
    holder = _make_teacher(db_session, school, "IX7-holder")
    headers = _login(client, admin.email)
    workbook = _xlsx(teachers=[("Ravi Kumar", "ravi.ix7@example.com", "", "", "5A")],
                     students=[("Tara Das", 5, "A", 1)])
    real_make_plan = setup.make_plan
    calls = []

    def plan_then_lose_the_race(db, school_, *args, **kwargs):
        plan = real_make_plan(db, school_, *args, **kwargs)
        calls.append(1)
        # The import plans twice since Phase 5 Batch 3: once before the
        # school lock (to hash first passwords outside it), once under it.
        # The race this guards is after the plan made under the lock.
        if len(calls) == 2:
            _assign_teacher_section(db, holder, course.id, "A")  # given out after the plan was made
        return plan

    monkeypatch.setattr(setup, "make_plan", plan_then_lose_the_race)

    response = _post(client, headers, "setup/import", workbook)

    assert response.status_code == 409, response.text
    assert _body(response)["message"] == (
        "5A Mathematics was given to another teacher while this workbook was being imported, so nothing was "
        "imported. Check the workbook again."
    )
    db_session.expire_all()
    assert db_session.query(User).filter(User.email == "ravi.ix7@example.com").first() is None


def test_a_workbook_cannot_give_a_class_to_a_deactivated_teacher(client, db_session):
    school, admin, course = _world(db_session, "IX8")
    gone = _make_teacher(db_session, school, "IX8")
    gone.is_active = False
    db_session.commit()
    headers = _login(client, admin.email)

    checked = _post(client, headers, "setup/check", _xlsx(teachers=[("Teacher IX8", gone.user.email, "", "", "5A")]))

    assert checked.status_code == 200, checked.text
    assert [p["message"] for p in checked.json()["problems"]] == [
        "Teacher IX8's account is deactivated, so they can't be given 5A Mathematics. Reactivate them under "
        "Teachers & Students first, or take this row out."
    ]


# --- the read-only report ---------------------------------------------------------------------


def test_the_report_finds_case_twins_inactive_holders_and_unnormal_sections(db_session):
    from scripts.report_teacher_assignment_state import collect

    school = _make_school(db_session, "RP1")
    course, _d, _v = _get_or_create_board_course(db_session, "RP1")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    a, b = _make_teacher(db_session, school, "RP1a"), _make_teacher(db_session, school, "RP1b")
    gone = _make_teacher(db_session, school, "RP1c")
    gone.is_active = False
    db_session.add_all([
        _row(school, a, level, course, section="A"),
        _row(school, b, level, course, section="a"),  # the index sees two sections; the report sees one
        _row(school, gone, level, course, section="C"),
        _row(school, b, level, course, section="d", end=date(2026, 6, 1)),  # ended: left alone
    ])
    db_session.commit()

    found = collect(db_session)

    mine = lambda rows: [r for r in rows if r["school"] == school.name]  # noqa: E731
    assert mine(found["duplicates"]) == [{"school": school.name, "section": "5A Mathematics", "openRows": 2}]
    assert mine(found["inactiveHolders"]) == [{"school": school.name, "teacherCode": "TCH-RP1c", "openRows": 1}]
    assert mine(found["unnormalSections"]) == [{"school": school.name, "section": "5[a] Mathematics"}]
