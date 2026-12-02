"""A-022 and A-034 (Phase 3 Group 6, 2 Dec 2026).

A-022: asking about another school's school, account, student, teaching
assignment or calendar entry was answered 403 "You can only ... your own
school", which told the caller the id was real. The platform rule is that
another school's id gets exactly the answer a made-up id gets. Each test
here sends both and compares the two answers whole (status and body, less
the request id), so a later change to one sentence can't reopen the gap.

A-034: a school admin could open a chapter of another board by id, though
the chapter list hid it.

Shailesh's decisions (2 Dec 2026): (a) another school's ADMIN account is a
404 too, while an admin of the caller's own school keeps its 403; (c) the
practice-set list is limited for teachers and school admins to what they
could assign.

From the advisor at PLAN: assert the 404 outright at the request level;
where a route checks a second input, send a bad second input too, so the
school check is proven to come first.
"""
from app.models import (
    Board,
    BoardCourse,
    Chapter,
    ClassLevel,
    CurriculumVersion,
    LearningActivity,
    SchoolCurriculumMap,
)
from tests.test_learning import (
    _assign_teacher_section,
    _get_or_create_board_course,
    _login,
    _make_chapter_with_skills,
    _make_school,
    _make_school_admin,
    _make_sectioned_student,
    _make_super_admin,
    _make_teacher,
)

MADE_UP = "00000000-0000-0000-0000-000000000000"


def _as(client, email) -> dict:
    """Signs in as this person only. Each role keeps its own session
    cookie, so a test that switches people drops the last one first."""
    client.cookies.clear()
    return _login(client, email)


def _answer(response) -> tuple[int, dict]:
    detail = dict(response.json()["detail"])
    detail.pop("requestId", None)
    return response.status_code, detail


def _same_as_made_up(other, made_up, message):
    """Another school's id and a made-up id get one answer: a 404 with this
    sentence."""
    assert _answer(other) == _answer(made_up), (other.text, made_up.text)
    assert _answer(other) == (404, {"code": "NOT_FOUND", "message": message, "details": {}}), other.text


def _two_schools(db, sx):
    mine = _make_school(db, f"{sx}M")
    theirs = _make_school(db, f"{sx}T")
    admin = _make_school_admin(db, mine, f"{sx}M")
    return mine, theirs, admin


# --- A-022: roster -------------------------------------------------------------------------------


def test_creating_a_person_in_another_school_reads_like_a_made_up_school(client, db_session):
    _mine, theirs, admin = _two_schools(db_session, "G6R1")
    headers = _as(client, admin.email)
    body = {"role": "TEACHER", "fullName": "Cross School Teacher"}

    other = client.post("/api/roster/people", json={**body, "schoolId": theirs.id}, headers=headers)
    made_up = client.post("/api/roster/people", json={**body, "schoolId": MADE_UP}, headers=headers)

    _same_as_made_up(other, made_up, "That school couldn't be found.")


def test_listing_another_schools_people_reads_like_a_made_up_school(client, db_session):
    _mine, theirs, admin = _two_schools(db_session, "G6R2")
    headers = _as(client, admin.email)

    other = client.get("/api/roster/people", params={"schoolId": theirs.id}, headers=headers)
    made_up = client.get("/api/roster/people", params={"schoolId": MADE_UP}, headers=headers)

    _same_as_made_up(other, made_up, "That school couldn't be found.")


def test_managing_another_schools_teacher_student_or_admin_reads_like_a_made_up_account(client, db_session):
    _mine, theirs, admin = _two_schools(db_session, "G6R3")
    their_teacher = _make_teacher(db_session, theirs, "G6R3T")
    their_student = _make_sectioned_student(db_session, theirs, "G6R3S", class_name="5", section="A")
    their_admin = _make_school_admin(db_session, theirs, "G6R3T")
    headers = _as(client, admin.email)

    made_up = client.patch(f"/api/roster/people/{MADE_UP}/status", json={"isActive": False}, headers=headers)
    for user_id in (their_teacher.user_id, their_student.user_id, their_admin.id):
        other = client.patch(f"/api/roster/people/{user_id}/status", json={"isActive": False}, headers=headers)
        _same_as_made_up(other, made_up, "That account couldn't be found.")

    made_up = client.post(f"/api/roster/people/{MADE_UP}/reset-password", headers=headers)
    for user_id in (their_teacher.user_id, their_student.user_id, their_admin.id):
        other = client.post(f"/api/roster/people/{user_id}/reset-password", headers=headers)
        _same_as_made_up(other, made_up, "That account couldn't be found.")

    made_up = client.post(f"/api/roster/people/{MADE_UP}/unlock", headers=headers)
    for user_id in (their_teacher.user_id, their_student.user_id, their_admin.id):
        other = client.post(f"/api/roster/people/{user_id}/unlock", headers=headers)
        _same_as_made_up(other, made_up, "That account couldn't be found.")


def test_an_admin_of_the_same_school_still_gets_the_plain_refusal(client, db_session):
    """(a) A fellow admin of the caller's own school is someone the caller
    can already see, so the Super-Admin-only refusal stays a 403."""
    mine, _theirs, admin = _two_schools(db_session, "G6R4")
    colleague = _make_school_admin(db_session, mine, "G6R4C")
    headers = _as(client, admin.email)

    response = client.patch(f"/api/roster/people/{colleague.id}/status", json={"isActive": False}, headers=headers)

    assert _answer(response) == (
        403,
        {"code": "FORBIDDEN", "message": "Only a Super Admin can change an Admin account's status.", "details": {}},
    )


def test_own_school_people_are_still_managed(client, db_session):
    mine, _theirs, admin = _two_schools(db_session, "G6R5")
    student = _make_sectioned_student(db_session, mine, "G6R5S", class_name="5", section="A")
    headers = _as(client, admin.email)

    response = client.patch(f"/api/roster/people/{student.user_id}/status", json={"isActive": False}, headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["isActive"] is False


# --- A-022: learning -----------------------------------------------------------------------------


def test_foundation_repair_for_another_schools_student_reads_like_a_made_up_student(client, db_session):
    mine, theirs, admin = _two_schools(db_session, "G6L1")
    chapter, lessons = _make_chapter_with_skills(db_session, "G6L1")
    their_student = _make_sectioned_student(db_session, theirs, "G6L1S", class_name="5", section="A")
    teacher = _make_teacher(db_session, mine, "G6L1")
    _assign_teacher_section(db_session, teacher, chapter.board_course_id, "A")

    def ask(headers, student_id):
        return client.get(
            "/api/learning/foundation-repair",
            params={"studentId": student_id, "conceptLessonId": lessons[0].id},
            headers=headers,
        )

    headers = _as(client, admin.email)
    _same_as_made_up(ask(headers, their_student.id), ask(headers, MADE_UP), "That student couldn't be found.")

    headers = _as(client, teacher.user.email)
    _same_as_made_up(ask(headers, their_student.id), ask(headers, MADE_UP), "That student couldn't be found.")


def test_approving_foundation_repair_checks_the_school_before_the_lesson(client, db_session):
    """A made-up lesson id beside another school's student must not turn the
    answer into "lesson not found": that would confirm the student is real."""
    mine, theirs, _admin = _two_schools(db_session, "G6L2")
    their_student = _make_sectioned_student(db_session, theirs, "G6L2S", class_name="5", section="A")
    teacher = _make_teacher(db_session, mine, "G6L2")
    headers = _as(client, teacher.user.email)

    def approve(student_id):
        return client.post(
            "/api/learning/foundation-repair/approve",
            json={"studentId": student_id, "conceptLessonId": MADE_UP},
            headers=headers,
        )

    _same_as_made_up(approve(their_student.id), approve(MADE_UP), "That student couldn't be found.")


def test_another_schools_section_students_read_like_a_made_up_school(client, db_session):
    _mine, theirs, admin = _two_schools(db_session, "G6L3")
    _get_or_create_board_course(db_session, "G6L3")  # class 5 exists
    headers = _as(client, admin.email)

    def ask(school_id):
        return client.get(
            "/api/learning/section-students",
            params={"className": "5", "section": "A", "schoolId": school_id},
            headers=headers,
        )

    _same_as_made_up(ask(theirs.id), ask(MADE_UP), "That school couldn't be found.")


# --- A-022: teacher assignments ------------------------------------------------------------------


def test_assigning_a_teacher_in_another_school_reads_like_a_made_up_school(client, db_session):
    _mine, theirs, admin = _two_schools(db_session, "G6T1")
    course, _d, _v = _get_or_create_board_course(db_session, "G6T1")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    their_teacher = _make_teacher(db_session, theirs, "G6T1")
    headers = _as(client, admin.email)
    body = {"teacherId": their_teacher.id, "classLevelId": level.id, "section": "A",
            "boardCourseId": course.id, "startDate": "2026-04-01"}

    other = client.post("/api/teacher-assignments", json={**body, "schoolId": theirs.id}, headers=headers)
    made_up = client.post("/api/teacher-assignments", json={**body, "schoolId": MADE_UP}, headers=headers)
    _same_as_made_up(other, made_up, "That school couldn't be found.")

    other = client.get("/api/teacher-assignments", params={"schoolId": theirs.id}, headers=headers)
    made_up = client.get("/api/teacher-assignments", params={"schoolId": MADE_UP}, headers=headers)
    _same_as_made_up(other, made_up, "That school couldn't be found.")


def test_transferring_another_schools_class_reads_like_a_made_up_assignment(client, db_session):
    mine, theirs, admin = _two_schools(db_session, "G6T2")
    course, _d, _v = _get_or_create_board_course(db_session, "G6T2")
    their_teacher = _make_teacher(db_session, theirs, "G6T2")
    their_row = _assign_teacher_section(db_session, their_teacher, course.id, "A")
    my_teacher = _make_teacher(db_session, mine, "G6T2M")
    headers = _as(client, admin.email)

    def transfer(assignment_id):
        # A bad date as the second input: the school check must answer first.
        return client.post(
            f"/api/teacher-assignments/{assignment_id}/transfer",
            json={"newTeacherId": my_teacher.id, "transferDate": "not-a-date"},
            headers=headers,
        )

    _same_as_made_up(transfer(their_row.id), transfer(MADE_UP), "That teaching assignment couldn't be found.")


def test_a_super_admin_naming_a_made_up_school_is_told_so(client, db_session):
    """Before, a Super Admin's made-up school went on to "That teacher
    couldn't be found in this school." The school is now checked first."""
    school = _make_school(db_session, "G6T3")
    course, _d, _v = _get_or_create_board_course(db_session, "G6T3")
    level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").one()
    teacher = _make_teacher(db_session, school, "G6T3")
    super_admin = _make_super_admin(db_session, "G6T3")
    headers = _as(client, super_admin.email)

    assign = client.post(
        "/api/teacher-assignments",
        json={"schoolId": MADE_UP, "teacherId": teacher.id, "classLevelId": level.id, "section": "A",
              "boardCourseId": course.id, "startDate": "2026-04-01"},
        headers=headers,
    )
    calendar = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"schoolId": MADE_UP, "boardCourseId": course.id, "chapterId": MADE_UP},
        headers=headers,
    )

    for response in (assign, calendar):
        assert _answer(response) == (404, {"code": "NOT_FOUND", "message": "That school couldn't be found.", "details": {}})


# --- A-022: curriculum calendar ------------------------------------------------------------------


def test_another_schools_calendar_reads_like_a_made_up_school_or_entry(client, db_session):
    mine, theirs, admin = _two_schools(db_session, "G6C1")
    chapter, _lessons = _make_chapter_with_skills(db_session, "G6C1")
    their_map = SchoolCurriculumMap(
        school_id=theirs.id, board_course_id=chapter.board_course_id, chapter_id=chapter.id, class_name="5"
    )
    db_session.add(their_map)
    db_session.commit()
    teacher = _make_teacher(db_session, mine, "G6C1")
    gone = "That chapter is no longer in this school's calendar. It may have been removed."

    headers = _as(client, admin.email)
    body = {"boardCourseId": chapter.board_course_id, "chapterId": chapter.id}
    other = client.post("/api/curriculum-admin/school-curriculum-maps", json={**body, "schoolId": theirs.id}, headers=headers)
    made_up = client.post("/api/curriculum-admin/school-curriculum-maps", json={**body, "schoolId": MADE_UP}, headers=headers)
    _same_as_made_up(other, made_up, "That school couldn't be found.")

    other = client.get("/api/curriculum-admin/school-curriculum-maps", params={"schoolId": theirs.id}, headers=headers)
    made_up = client.get("/api/curriculum-admin/school-curriculum-maps", params={"schoolId": MADE_UP}, headers=headers)
    _same_as_made_up(other, made_up, "That school couldn't be found.")

    # A teacher id that doesn't exist as the second input: the entry's
    # school must answer first.
    patch = {"teacherId": MADE_UP, "plannedStartDate": "2026-06-01"}
    other = client.patch(f"/api/curriculum-admin/school-curriculum-maps/{their_map.id}", json=patch, headers=headers)
    made_up = client.patch(f"/api/curriculum-admin/school-curriculum-maps/{MADE_UP}", json=patch, headers=headers)
    _same_as_made_up(other, made_up, gone)

    other = client.delete(f"/api/curriculum-admin/school-curriculum-maps/{their_map.id}", headers=headers)
    made_up = client.delete(f"/api/curriculum-admin/school-curriculum-maps/{MADE_UP}", headers=headers)
    _same_as_made_up(other, made_up, gone)
    db_session.expire_all()
    assert db_session.get(SchoolCurriculumMap, their_map.id) is not None

    headers = _as(client, teacher.user.email)
    other = client.get("/api/curriculum-admin/school-curriculum-maps", params={"schoolId": theirs.id}, headers=headers)
    made_up = client.get("/api/curriculum-admin/school-curriculum-maps", params={"schoolId": MADE_UP}, headers=headers)
    _same_as_made_up(other, made_up, "That school couldn't be found.")


# --- A-034: a chapter of another board -----------------------------------------------------------


def _icse_chapter(db, sx, discipline_id, *, status="PUBLISHED"):
    board = db.query(Board).filter(Board.code == "ICSE").first()
    if not board:
        board = Board(code="ICSE", display_name="ICSE")
        db.add(board)
        db.flush()
    level = db.query(ClassLevel).filter(ClassLevel.code == "5").one()
    course = BoardCourse(board_id=board.id, class_level_id=level.id, code=f"IMATH-{sx}", display_name="Mathematics",
                         status="PUBLISHED")
    version = CurriculumVersion(board_id=board.id, code=f"ICV-{sx}", label=f"ICV-{sx}", status="PUBLISHED")
    db.add_all([course, version])
    db.flush()
    chapter = Chapter(discipline_id=discipline_id, board_course_id=course.id, curriculum_version_id=version.id,
                      code=f"ICH-{sx}", chapter_no=1, title=f"ICSE Chapter {sx}", status=status)
    db.add(chapter)
    db.commit()
    return chapter


def test_a_chapter_of_another_board_reads_like_a_made_up_chapter(client, db_session):
    mine, _theirs, admin = _two_schools(db_session, "G6B1")  # a CBSE school
    own, _lessons = _make_chapter_with_skills(db_session, "G6B1")
    other_board = _icse_chapter(db_session, "G6B1", own.discipline_id)
    headers = _as(client, admin.email)

    response = client.get(f"/api/curriculum-admin/chapters/{own.id}", headers=headers)
    assert response.status_code == 200, response.text

    other = client.get(f"/api/curriculum-admin/chapters/{other_board.id}", headers=headers)
    made_up = client.get(f"/api/curriculum-admin/chapters/{MADE_UP}", headers=headers)
    _same_as_made_up(other, made_up, "That chapter couldn't be found. It may have been removed.")


def test_a_chapter_opens_exactly_when_the_list_shows_it(client, db_session):
    """Parity with list_chapters, the rule A-034 asks for."""
    mine, _theirs, admin = _two_schools(db_session, "G6B2")
    own, _lessons = _make_chapter_with_skills(db_session, "G6B2")
    other_board = _icse_chapter(db_session, "G6B2", own.discipline_id)
    headers = _as(client, admin.email)

    listed = {c["id"] for c in client.get("/api/curriculum-admin/chapters", headers=headers).json()["chapters"]}
    for chapter in (own, other_board):
        opened = client.get(f"/api/curriculum-admin/chapters/{chapter.id}", headers=headers).status_code == 200
        assert opened == (chapter.id in listed), chapter.title


def test_a_school_with_no_board_set_still_sees_every_board(client, db_session):
    """The board rule never locks a school out over a missing board."""
    mine, _theirs, admin = _two_schools(db_session, "G6B3")
    mine.board = None
    db_session.commit()
    own, _lessons = _make_chapter_with_skills(db_session, "G6B3")
    other_board = _icse_chapter(db_session, "G6B3", own.discipline_id)
    headers = _as(client, admin.email)

    response = client.get(f"/api/curriculum-admin/chapters/{other_board.id}", headers=headers)

    assert response.status_code == 200, response.text


# --- (c): the practice-set list ------------------------------------------------------------------


def _activity(db, chapter, title, status):
    row = LearningActivity(chapter_id=chapter.id, activity_type="PRACTICE", title=title, status=status)
    db.add(row)
    db.commit()
    return row


def test_teachers_and_admins_see_only_practice_they_could_assign(client, db_session):
    mine, _theirs, admin = _two_schools(db_session, "G6P1")
    chapter, _lessons = _make_chapter_with_skills(db_session, "G6P1")
    published = _activity(db_session, chapter, "Published Set", "PUBLISHED")
    draft = _activity(db_session, chapter, "Draft Set", "DRAFT")
    draft_chapter = _icse_chapter(db_session, "G6P1D", chapter.discipline_id, status="DRAFT")
    _activity(db_session, draft_chapter, "Set Of A Draft Chapter", "PUBLISHED")
    other_board = _icse_chapter(db_session, "G6P1I", chapter.discipline_id)
    _activity(db_session, other_board, "Set Of Another Board", "PUBLISHED")
    # A CBSE chapter still in draft, so only the status rule hides it.
    cbse_course, _d, cbse_version = _get_or_create_board_course(db_session, "G6P1C")
    cbse_draft = Chapter(discipline_id=chapter.discipline_id, board_course_id=cbse_course.id,
                         curriculum_version_id=cbse_version.id, code="CH-G6P1C", chapter_no=2, title="Draft CBSE",
                         status="DRAFT")
    db_session.add(cbse_draft)
    db_session.commit()
    _activity(db_session, cbse_draft, "Set Of A Draft CBSE Chapter", "PUBLISHED")
    teacher = _make_teacher(db_session, mine, "G6P1")
    super_admin = _make_super_admin(db_session, "G6P1")

    def titles(headers, chapter_id):
        response = client.get("/api/learning/activities", params={"chapterId": chapter_id}, headers=headers)
        assert response.status_code == 200, response.text
        return [a["title"] for a in response.json()["activities"]]

    for person in (admin.email, teacher.user.email):
        headers = _as(client, person)
        assert titles(headers, chapter.id) == ["Published Set"]
        for hidden in (cbse_draft.id, draft_chapter.id, other_board.id):
            assert titles(headers, hidden) == [] == titles(headers, MADE_UP)

    headers = _as(client, super_admin.email)
    assert sorted(titles(headers, chapter.id)) == sorted([published.title, draft.title])
    assert titles(headers, cbse_draft.id) == ["Set Of A Draft CBSE Chapter"]
    assert titles(headers, other_board.id) == ["Set Of Another Board"]
