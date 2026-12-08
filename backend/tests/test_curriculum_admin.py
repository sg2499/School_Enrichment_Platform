"""Proves the Phase 2 curriculum-admin endpoints (routes_curriculum_admin.py):
Chapter/ConceptLesson/Question status transitions (SUPER_ADMIN-only, explicit
allow-listed transitions, chapter-publish readiness check) and
SchoolCurriculumMap create/list/delete (school-scoped to the acting ADMIN's
own school, or any school for SUPER_ADMIN).

Each test builds its own Chapter/ConceptLesson/Question rows directly via the
ORM with a unique code suffix -- the test DB is an in-memory SQLite instance
shared across the whole session (see conftest.py), not reset per test, so
distinct codes avoid cross-test collisions the same way test_auth.py/
test_platform.py/test_curriculum_import.py already do. Shared master data
(Board/ClassLevel/SubjectGroup/Discipline/BoardCourse) is get-or-created by
code, mirroring curriculum_import_service.py's own idempotent pattern, so it
doesn't matter which test file runs first.

ADMIN and SUPER_ADMIN each have their own session-cookie name (see
cookies.py -- split 18 Aug 2026 so both can be signed in at once in separate
browser tabs). Tests written before that split still set a chapter's status
directly on the ORM object instead of round-tripping the publish endpoint
through a second client when a test needs both a SUPER_ADMIN action
(publish) and an ADMIN action (map) -- left as-is since it's equivalent and
the publish endpoint itself already gets full coverage from the
SUPER_ADMIN-only tests below.
"""
import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.core.security import hash_password
from app.models import (
    Board,
    BoardCourse,
    Chapter,
    ClassLevel,
    ConceptLesson,
    CurriculumVersion,
    Discipline,
    Question,
    School,
    SchoolAdmin,
    SchoolCurriculumMap,
    SubjectGroup,
    Teacher,
    User,
)

PASSWORD = "Passw0rd1"

# Fixed TOTP secret for every ADMIN/SUPER_ADMIN test fixture below (2026-08-19
# security hardening: 2FA is now mandatory for both roles, see
# dependencies.py's MANDATORY_2FA_ROLES). A shared, known secret -- rather
# than each test calling the real /2fa/setup endpoint -- keeps every existing
# test's login a one-liner via _login()'s built-in challenge handling; the
# setup/enable flow itself gets its own dedicated coverage in
# tests/test_mandatory_2fa.py.
TEST_TOTP_SECRET = pyotp.random_base32()


def _get_or_create_board_course(db):
    board = db.query(Board).filter(Board.code == "CBSE").first()
    if not board:
        board = Board(code="CBSE", display_name="CBSE")
        db.add(board)
        db.flush()

    class_level = db.query(ClassLevel).filter(ClassLevel.code == "5").first()
    if not class_level:
        class_level = ClassLevel(code="5", display_name="Class 5", display_order=5)
        db.add(class_level)
        db.flush()

    subject_group = db.query(SubjectGroup).filter(SubjectGroup.code == "SCIENCE").first()
    if not subject_group:
        subject_group = SubjectGroup(code="SCIENCE", display_name="Science Group")
        db.add(subject_group)
        db.flush()

    discipline = db.query(Discipline).filter(Discipline.code == "MATHEMATICS").first()
    if not discipline:
        discipline = Discipline(code="MATHEMATICS", display_name="Mathematics", subject_group_id=subject_group.id)
        db.add(discipline)
        db.flush()

    board_course = (
        db.query(BoardCourse)
        .filter(
            BoardCourse.board_id == board.id,
            BoardCourse.class_level_id == class_level.id,
            BoardCourse.code == "MATHEMATICS",
        )
        .first()
    )
    if not board_course:
        board_course = BoardCourse(
            board_id=board.id,
            class_level_id=class_level.id,
            code="MATHEMATICS",
            display_name="Mathematics",
            status="DRAFT",
        )
        db.add(board_course)
        db.flush()

    curriculum_version = (
        db.query(CurriculumVersion)
        .filter(CurriculumVersion.board_id == board.id, CurriculumVersion.code == "2026-27")
        .first()
    )
    if not curriculum_version:
        curriculum_version = CurriculumVersion(
            board_id=board.id, code="2026-27", label="2026-27", status="PUBLISHED", effective_from="2026-04-01"
        )
        db.add(curriculum_version)
        db.flush()

    db.commit()
    return board_course, discipline, curriculum_version


def _make_chapter(db, suffix: str, status: str = "DRAFT"):
    board_course, discipline, curriculum_version = _get_or_create_board_course(db)
    chapter = Chapter(
        discipline_id=discipline.id,
        board_course_id=board_course.id,
        curriculum_version_id=curriculum_version.id,
        code=f"CH-ADMIN-{suffix}",
        chapter_no=900,
        title=f"Admin Test Chapter {suffix}",
        status=status,
    )
    db.add(chapter)
    db.commit()
    db.refresh(chapter)
    return chapter, board_course


def _add_lesson_with_question(db, chapter, suffix: str, lesson_status="DRAFT", question_status="DRAFT"):
    lesson = ConceptLesson(chapter_id=chapter.id, code=f"SKL-{suffix}", title=f"Skill {suffix}", status=lesson_status)
    db.add(lesson)
    db.flush()
    question = Question(
        concept_lesson_id=lesson.id,
        code=f"Q-{suffix}",
        question_type="Single Select",
        stem="2 + 2 = ?",
        correct_answer="4",
        status=question_status,
    )
    db.add(question)
    db.commit()
    db.refresh(lesson)
    return lesson, question


def _make_super_admin(db, email: str) -> User:
    # totp_enabled=True: 2FA is mandatory for ADMIN/SUPER_ADMIN as of the
    # 2026-08-19 security hardening (dependencies.py's MANDATORY_2FA_ROLES
    # check) -- without this, every curriculum-admin test below would be
    # blocked with a 403 TWO_FACTOR_SETUP_REQUIRED before its role check
    # ever ran. These tests exercise curriculum-admin behaviour, not 2FA
    # itself, so the fixture just pre-enrolls the account.
    user = User(
        full_name="Platform Super Admin",
        email=email,
        password_hash=hash_password(PASSWORD),
        role="SUPER_ADMIN",
        totp_enabled=True,
        totp_secret=TEST_TOTP_SECRET,
    )
    db.add(user)
    db.commit()
    return user


def _make_school_admin(db, email: str, school_name: str):
    school = School(name=school_name, board="CBSE", city="Bengaluru")
    db.add(school)
    db.flush()
    user = User(
        full_name="School Admin",
        email=email,
        password_hash=hash_password(PASSWORD),
        role="ADMIN",
        totp_enabled=True,
        totp_secret=TEST_TOTP_SECRET,
    )
    db.add(user)
    db.flush()
    db.add(SchoolAdmin(user_id=user.id, school_id=school.id))
    db.commit()
    return user, school


def _login(client, email: str) -> dict:
    """Logs in and returns the X-CSRF-Token header every mutating request in
    these tests must attach. get_current_user() (dependencies.py) requires
    it for any cookie-authenticated POST/PUT/PATCH/DELETE -- the double-
    submit CSRF check (see cookies.py) -- so a bare client.post/patch/delete
    after login gets rejected with a CSRF 403 before role checks ever run.

    Every ADMIN/SUPER_ADMIN fixture in this file has 2FA pre-enrolled with
    TEST_TOTP_SECRET (2026-08-19 security hardening), so /auth/login now
    returns a challenge instead of a session for them -- this transparently
    completes that second step with a freshly computed TOTP code so every
    existing call site here keeps working as a one-line login.
    """
    response = client.post("/api/auth/login", json={"identifier": email, "password": PASSWORD})
    assert response.status_code == 200
    body = response.json()
    if body.get("twoFactorRequired"):
        verify_response = client.post(
            "/api/auth/2fa/verify-login",
            json={"challengeToken": body["challengeToken"], "code": pyotp.TOTP(TEST_TOTP_SECRET).now()},
        )
        assert verify_response.status_code == 200
    csrf_token = client.cookies.get("se_csrf")
    assert csrf_token
    return {"x-csrf-token": csrf_token}


# --- Chapter status transitions ------------------------------------------


def test_super_admin_can_list_and_view_chapter(client, db_session):
    chapter, _ = _make_chapter(db_session, "list01")
    _add_lesson_with_question(db_session, chapter, "list01")
    _make_super_admin(db_session, "sa-list01@example.com")
    _login(client, "sa-list01@example.com")

    list_response = client.get("/api/curriculum-admin/chapters", params={"status": "DRAFT"})
    assert list_response.status_code == 200
    codes = [c["code"] for c in list_response.json()["chapters"]]
    assert "CH-ADMIN-list01" in codes

    detail_response = client.get(f"/api/curriculum-admin/chapters/{chapter.id}")
    assert detail_response.status_code == 200
    body = detail_response.json()
    assert body["conceptLessonCount"] == 1
    assert body["questionCount"] == 1
    assert body["conceptLessons"][0]["code"] == "SKL-list01"


def test_school_admin_only_sees_published_chapters(client, db_session):
    draft_chapter, _ = _make_chapter(db_session, "vis01", status="DRAFT")
    published_chapter, _ = _make_chapter(db_session, "vis02", status="PUBLISHED")
    _make_school_admin(db_session, "admin-vis01@example.com", "Visibility Test School")
    _login(client, "admin-vis01@example.com")

    # A status filter from an ADMIN is overridden, not honoured -- they only
    # ever see PUBLISHED regardless of what they ask for.
    list_response = client.get("/api/curriculum-admin/chapters", params={"status": "DRAFT"})
    assert list_response.status_code == 200
    codes = [c["code"] for c in list_response.json()["chapters"]]
    assert "CH-ADMIN-vis02" in codes
    assert "CH-ADMIN-vis01" not in codes

    published_detail = client.get(f"/api/curriculum-admin/chapters/{published_chapter.id}")
    assert published_detail.status_code == 200

    draft_detail = client.get(f"/api/curriculum-admin/chapters/{draft_chapter.id}")
    assert draft_detail.status_code == 404


def test_board_courses_listing_available_to_both_roles(client, db_session):
    _get_or_create_board_course(db_session)
    _make_school_admin(db_session, "admin-bc01@example.com", "Board Course Test School")
    _login(client, "admin-bc01@example.com")

    response = client.get("/api/curriculum-admin/board-courses")
    assert response.status_code == 200
    courses = response.json()["boardCourses"]
    assert any(c["code"] == "MATHEMATICS" and c["boardCode"] == "CBSE" for c in courses)


def test_schools_listing_is_super_admin_only(client, db_session):
    """Also doubles as the regression test for the 18 Aug 2026 cookie split:
    ADMIN and SUPER_ADMIN now each get their own cookie name, so two
    separate TestClient instances sharing the same app/db (one per "browser
    tab") can be signed in as each role at once without either kicking the
    other out -- exactly the scenario the split was built for.
    """
    _make_school_admin(db_session, "admin-sl01@example.com", "Schools Listing Test School")
    _make_super_admin(db_session, "sa-sl01@example.com")

    admin_tab = TestClient(client.app)
    sa_tab = TestClient(client.app)

    _login(admin_tab, "admin-sl01@example.com")
    _login(sa_tab, "sa-sl01@example.com")

    # Both sessions coexist -- the admin tab is still unaffected by the
    # super-admin login that happened in the "other tab".
    admin_response = admin_tab.get("/api/curriculum-admin/schools")
    assert admin_response.status_code == 403

    sa_response = sa_tab.get("/api/curriculum-admin/schools")
    assert sa_response.status_code == 200
    names = [s["name"] for s in sa_response.json()["schools"]]
    assert "Schools Listing Test School" in names


def test_chapter_status_rejects_invalid_jump(client, db_session):
    chapter, _ = _make_chapter(db_session, "jump01")
    _make_super_admin(db_session, "sa-jump01@example.com")
    csrf = _login(client, "sa-jump01@example.com")

    response = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "PUBLISHED"}, headers=csrf)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "INVALID_STATUS_TRANSITION"


def test_chapter_publish_requires_review_and_ready_questions(client, db_session):
    chapter, _ = _make_chapter(db_session, "pub01")
    _lesson, question = _add_lesson_with_question(db_session, chapter, "pub01", question_status="DRAFT")
    _make_super_admin(db_session, "sa-pub01@example.com")
    csrf = _login(client, "sa-pub01@example.com")

    to_review = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "REVIEW"}, headers=csrf)
    assert to_review.status_code == 200
    assert to_review.json()["status"] == "REVIEW"

    not_ready = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "PUBLISHED"}, headers=csrf)
    assert not_ready.status_code == 409
    assert not_ready.json()["detail"]["code"] == "CHAPTER_NOT_READY"
    assert "SKL-pub01" in not_ready.json()["detail"]["details"]["conceptLessonsMissingQuestions"]

    approve_question = client.patch(
        f"/api/curriculum-admin/questions/{question.id}/status", json={"status": "SME_REVIEW"}, headers=csrf
    )
    assert approve_question.status_code == 200
    approve_question = client.patch(
        f"/api/curriculum-admin/questions/{question.id}/status", json={"status": "APPROVED"}, headers=csrf
    )
    assert approve_question.status_code == 200

    published = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "PUBLISHED"}, headers=csrf)
    assert published.status_code == 200
    assert published.json()["status"] == "PUBLISHED"


def test_chapter_publish_rejects_chapter_with_no_lessons(client, db_session):
    chapter, _ = _make_chapter(db_session, "empty01")
    _make_super_admin(db_session, "sa-empty01@example.com")
    csrf = _login(client, "sa-empty01@example.com")

    client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "REVIEW"}, headers=csrf)
    response = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "PUBLISHED"}, headers=csrf)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "CHAPTER_NOT_READY"


def test_admin_cannot_transition_chapter_status(client, db_session):
    chapter, _ = _make_chapter(db_session, "forbid01")
    _make_school_admin(db_session, "admin-forbid01@example.com", "Forbid Test School")
    csrf = _login(client, "admin-forbid01@example.com")

    response = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "REVIEW"}, headers=csrf)
    assert response.status_code == 403


def test_concept_lesson_status_transition(client, db_session):
    chapter, _ = _make_chapter(db_session, "lesson01")
    lesson, _ = _add_lesson_with_question(db_session, chapter, "lesson01")
    _make_super_admin(db_session, "sa-lesson01@example.com")
    csrf = _login(client, "sa-lesson01@example.com")

    response = client.patch(f"/api/curriculum-admin/concept-lessons/{lesson.id}/status", json={"status": "REVIEW"}, headers=csrf)
    assert response.status_code == 200
    assert response.json()["status"] == "REVIEW"

    invalid = client.patch(f"/api/curriculum-admin/concept-lessons/{lesson.id}/status", json={"status": "ARCHIVED"}, headers=csrf)
    assert invalid.status_code == 409


def test_super_admin_can_read_full_question_content_for_review(client, db_session):
    """The actual regression test for the content-review gap Shailesh flagged
    18 Aug 2026: clicking "Review" in the studio moved straight to a Publish
    button with no way to see what was being published. This proves the new
    GET .../questions endpoint surfaces the real stem/options/correct answer
    (not just a status badge), and that it's still SUPER_ADMIN-only like
    every other endpoint that touches unreviewed master content."""
    chapter, _ = _make_chapter(db_session, "qcontent01")
    lesson, question = _add_lesson_with_question(db_session, chapter, "qcontent01")
    _make_super_admin(db_session, "sa-qcontent01@example.com")
    _make_school_admin(db_session, "admin-qcontent01@example.com", "Question Content Test School")

    _login(client, "sa-qcontent01@example.com")
    response = client.get(f"/api/curriculum-admin/concept-lessons/{lesson.id}/questions")
    assert response.status_code == 200
    questions = response.json()["questions"]
    assert len(questions) == 1
    assert questions[0]["id"] == question.id
    assert questions[0]["stem"] == "2 + 2 = ?"
    assert questions[0]["correctAnswer"] == "4"
    assert questions[0]["status"] == "DRAFT"

    missing = client.get("/api/curriculum-admin/concept-lessons/does-not-exist/questions")
    assert missing.status_code == 404

    _login(client, "admin-qcontent01@example.com")
    forbidden = client.get(f"/api/curriculum-admin/concept-lessons/{lesson.id}/questions")
    assert forbidden.status_code == 403


def test_get_questions_lazily_computes_and_persists_quality_status(client, db_session):
    """The Single Select question _add_lesson_with_question creates has no
    options at all, which the structural check correctly flags. Confirms
    the lazy-compute-on-read behavior actually writes the result back (not
    just returns it), so a reviewer opening the same lesson twice doesn't
    recompute for nothing, and so bulk-approve later sees a real status."""
    chapter, _ = _make_chapter(db_session, "quality01")
    lesson, question = _add_lesson_with_question(db_session, chapter, "quality01")
    assert question.quality_status == "UNCHECKED"
    _make_super_admin(db_session, "sa-quality01@example.com")
    _login(client, "sa-quality01@example.com")

    response = client.get(f"/api/curriculum-admin/concept-lessons/{lesson.id}/questions")
    assert response.status_code == 200
    body = response.json()["questions"][0]
    assert body["qualityStatus"] == "FLAGGED"
    assert any("option" in f.lower() for f in body["qualityFlags"])

    db_session.refresh(question)
    assert question.quality_status == "FLAGGED"
    assert question.quality_checked_at is not None


def test_recheck_quality_endpoint_forces_full_recompute(client, db_session):
    chapter, _ = _make_chapter(db_session, "quality02")
    lesson, _question = _add_lesson_with_question(db_session, chapter, "quality02")
    _make_super_admin(db_session, "sa-quality02@example.com")
    csrf = _login(client, "sa-quality02@example.com")

    response = client.post(f"/api/curriculum-admin/concept-lessons/{lesson.id}/questions/recheck-quality", headers=csrf)
    assert response.status_code == 200
    assert response.json()["questions"][0]["qualityStatus"] == "FLAGGED"

    missing = client.post("/api/curriculum-admin/concept-lessons/does-not-exist/questions/recheck-quality", headers=csrf)
    assert missing.status_code == 404


def _add_question(db, lesson, code, **overrides):
    defaults = {
        "concept_lesson_id": lesson.id,
        "code": code,
        "question_type": "Numeric Entry",
        "stem": "Round 4,236 to the nearest 10.",
        "correct_answer": "4240",
        "status": "DRAFT",
    }
    defaults.update(overrides)
    question = Question(**defaults)
    db.add(question)
    db.commit()
    db.refresh(question)
    return question


def test_bulk_approve_lesson_only_advances_verified_by_default(client, db_session):
    chapter, _ = _make_chapter(db_session, "bulk01")
    lesson = ConceptLesson(chapter_id=chapter.id, code="SKL-bulk01", title="Skill bulk01", status="DRAFT")
    db_session.add(lesson)
    db_session.commit()
    db_session.refresh(lesson)

    verified_q = _add_question(db_session, lesson, "Q-BULK01-V", stem="Round 4,236 to the nearest 10.", correct_answer="4240")
    flagged_q = _add_question(db_session, lesson, "Q-BULK01-F", stem="", correct_answer="")
    unverified_q = _add_question(db_session, lesson, "Q-BULK01-U", stem="Explain your reasoning in one sentence.", correct_answer="Because.")

    _make_super_admin(db_session, "sa-bulk01@example.com")
    csrf = _login(client, "sa-bulk01@example.com")

    response = client.post(
        f"/api/curriculum-admin/concept-lessons/{lesson.id}/questions/bulk-approve",
        json={"includeUnverified": False},
        headers=csrf,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["approvedCount"] == 1
    assert body["skippedFlaggedCount"] == 1
    assert body["skippedUnverifiedCount"] == 1

    for q in (verified_q, flagged_q, unverified_q):
        db_session.refresh(q)
    assert verified_q.status == "APPROVED"
    assert flagged_q.status == "DRAFT"
    assert unverified_q.status == "DRAFT"


def test_bulk_approve_lesson_include_unverified_still_never_touches_flagged(client, db_session):
    chapter, _ = _make_chapter(db_session, "bulk02")
    lesson = ConceptLesson(chapter_id=chapter.id, code="SKL-bulk02", title="Skill bulk02", status="DRAFT")
    db_session.add(lesson)
    db_session.commit()
    db_session.refresh(lesson)

    flagged_q = _add_question(db_session, lesson, "Q-BULK02-F", stem="", correct_answer="")
    unverified_q = _add_question(db_session, lesson, "Q-BULK02-U", stem="Explain your reasoning in one sentence.", correct_answer="Because.")

    _make_super_admin(db_session, "sa-bulk02@example.com")
    csrf = _login(client, "sa-bulk02@example.com")

    response = client.post(
        f"/api/curriculum-admin/concept-lessons/{lesson.id}/questions/bulk-approve",
        json={"includeUnverified": True},
        headers=csrf,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["approvedCount"] == 1
    assert body["skippedFlaggedCount"] == 1

    db_session.refresh(flagged_q)
    db_session.refresh(unverified_q)
    assert flagged_q.status == "DRAFT"  # never bulk-approved, no matter what
    assert unverified_q.status == "APPROVED"


def test_bulk_approve_chapter_spans_every_lesson(client, db_session):
    chapter, _ = _make_chapter(db_session, "bulk03")
    lesson_a = ConceptLesson(chapter_id=chapter.id, code="SKL-bulk03a", title="A", status="DRAFT")
    lesson_b = ConceptLesson(chapter_id=chapter.id, code="SKL-bulk03b", title="B", status="DRAFT")
    db_session.add_all([lesson_a, lesson_b])
    db_session.commit()
    db_session.refresh(lesson_a)
    db_session.refresh(lesson_b)

    q_a = _add_question(db_session, lesson_a, "Q-BULK03-A", stem="Round 4,236 to the nearest 10.", correct_answer="4240")
    q_b = _add_question(db_session, lesson_b, "Q-BULK03-B", stem="What is the place value of 7 in 47,326?", correct_answer="7000")

    _make_super_admin(db_session, "sa-bulk03@example.com")
    csrf = _login(client, "sa-bulk03@example.com")

    response = client.post(
        f"/api/curriculum-admin/chapters/{chapter.id}/questions/bulk-approve",
        json={"includeUnverified": False},
        headers=csrf,
    )
    assert response.status_code == 200
    assert response.json()["approvedCount"] == 2

    db_session.refresh(q_a)
    db_session.refresh(q_b)
    assert q_a.status == "APPROVED"
    assert q_b.status == "APPROVED"


def test_bulk_approve_many_chapters_in_one_call(client, db_session):
    ch_a, _ = _make_chapter(db_session, "bulk05a")
    ch_b, _ = _make_chapter(db_session, "bulk05b")
    qs = []
    flagged = None
    for ch, tag in ((ch_a, "a"), (ch_b, "b")):
        lesson = ConceptLesson(chapter_id=ch.id, code=f"SKL-bulk05{tag}", title=tag, status="DRAFT")
        db_session.add(lesson)
        db_session.commit()
        db_session.refresh(lesson)
        qs.append(_add_question(db_session, lesson, f"Q-BULK05-{tag}V", stem=f"Round {4236 if tag == 'a' else 5378} to the nearest 10.", correct_answer="4240" if tag == "a" else "5380"))
        qs.append(_add_question(db_session, lesson, f"Q-BULK05-{tag}U", stem=f"Explain your reasoning in one sentence ({tag}).", correct_answer="Because."))
        if tag == "a":
            flagged = _add_question(db_session, lesson, "Q-BULK05-aF", stem="", correct_answer="")
    _make_super_admin(db_session, "sa-bulk05@example.com")
    csrf = _login(client, "sa-bulk05@example.com")
    response = client.post(
        "/api/curriculum-admin/chapters/questions/bulk-approve",
        json={"chapterIds": [ch_a.id, ch_b.id]},
        headers=csrf,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["approvedCount"] == 4, body
    assert body["skippedFlaggedCount"] == 1
    for q in qs + [flagged]:
        db_session.refresh(q)
    assert all(q.status == "APPROVED" for q in qs)
    assert flagged.status == "DRAFT"


def test_approve_and_publish_chapters_in_one_call(client, db_session):
    ready, _ = _make_chapter(db_session, "pub01a")
    blocked, _ = _make_chapter(db_session, "pub01b")
    lesson_r = ConceptLesson(chapter_id=ready.id, code="SKL-pub01a", title="a", status="DRAFT")
    lesson_b = ConceptLesson(chapter_id=blocked.id, code="SKL-pub01b", title="b", status="DRAFT")
    db_session.add_all([lesson_r, lesson_b])
    db_session.commit()
    db_session.refresh(lesson_r)
    db_session.refresh(lesson_b)
    q_ok = _add_question(db_session, lesson_r, "Q-PUB01-A", stem="Round 6,849 to the nearest 10.", correct_answer="6850")
    q_bad = _add_question(db_session, lesson_b, "Q-PUB01-B", stem="", correct_answer="")
    _make_super_admin(db_session, "sa-approvepub01@example.com")
    csrf = _login(client, "sa-approvepub01@example.com")
    response = client.post(
        "/api/curriculum-admin/chapters/approve-and-publish",
        json={"chapterIds": [ready.id, blocked.id]},
        headers=csrf,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["publishedChapters"] == [ready.code]
    assert [h["code"] for h in body["heldChapters"]] == [blocked.code]
    for o in (ready, blocked, q_ok, q_bad):
        db_session.refresh(o)
    assert ready.status == "PUBLISHED"
    assert blocked.status == "REVIEW"
    db_session.refresh(lesson_r)
    db_session.refresh(lesson_b)
    assert lesson_r.status == "PUBLISHED"
    assert lesson_b.status == "DRAFT"
    assert body["lessonsPublished"] == 1
    assert q_ok.status == "APPROVED"
    assert q_bad.status == "DRAFT"


def test_published_chapter_with_draft_practice_sets_is_finished_by_approve_and_publish(client, db_session):
    from app.models import LearningActivity, LearningActivityQuestion

    chapter, _ = _make_chapter(db_session, "pub02", status="PUBLISHED")
    lesson = ConceptLesson(chapter_id=chapter.id, code="SKL-pub02", title="c", status="PUBLISHED")
    db_session.add(lesson)
    db_session.commit()
    db_session.refresh(lesson)
    question = _add_question(db_session, lesson, "Q-PUB02-A", stem="Round 6,849 to the nearest 10.", correct_answer="6850", status="APPROVED")
    activity = LearningActivity(
        chapter_id=chapter.id, concept_lesson_id=lesson.id, activity_type="CORE_PRACTICE", title="c - Core Practice",
        sequence=1, status="DRAFT", source_assignment_code="CH77-P01",
    )
    db_session.add(activity)
    db_session.flush()
    db_session.add(LearningActivityQuestion(learning_activity_id=activity.id, question_id=question.id, sequence=1))
    db_session.commit()
    _make_super_admin(db_session, "sa-approvepub02@example.com")
    csrf = _login(client, "sa-approvepub02@example.com")

    def mine():
        rows = client.get("/api/curriculum-admin/chapters", headers=csrf).json()["chapters"]
        return next(r for r in rows if r["id"] == chapter.id)

    assert mine()["draftActivityCount"] == 1
    assert client.get(f"/api/curriculum-admin/chapters/{chapter.id}", headers=csrf).json()["draftActivityCount"] == 1
    response = client.post(
        "/api/curriculum-admin/chapters/approve-and-publish", json={"chapterIds": [chapter.id]}, headers=csrf
    )
    assert response.status_code == 200, response.text
    assert response.json()["activitiesPublished"] == 1
    assert mine()["draftActivityCount"] == 0


def test_bulk_approve_is_super_admin_only(client, db_session):
    chapter, _ = _make_chapter(db_session, "bulk04")
    lesson, _ = _add_lesson_with_question(db_session, chapter, "bulk04")
    _make_school_admin(db_session, "admin-bulk04@example.com", "Bulk Approve Test School")
    csrf = _login(client, "admin-bulk04@example.com")

    response = client.post(
        f"/api/curriculum-admin/concept-lessons/{lesson.id}/questions/bulk-approve",
        json={},
        headers=csrf,
    )
    assert response.status_code == 403


def test_bulk_chapter_status_send_all_to_review(client, db_session):
    chapter_a, _ = _make_chapter(db_session, "bulkstatus01", status="DRAFT")
    chapter_b, _ = _make_chapter(db_session, "bulkstatus02", status="DRAFT")
    chapter_c, _ = _make_chapter(db_session, "bulkstatus03", status="PUBLISHED")
    _make_super_admin(db_session, "sa-bulkstatus01@example.com")
    csrf = _login(client, "sa-bulkstatus01@example.com")

    response = client.post(
        "/api/curriculum-admin/chapters/bulk-status",
        json={"chapterIds": [chapter_a.id, chapter_b.id, chapter_c.id], "status": "REVIEW"},
        headers=csrf,
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body["updatedChapters"]) == {chapter_a.code, chapter_b.code}
    assert body["skippedChapters"] == [chapter_c.code]

    db_session.refresh(chapter_a)
    db_session.refresh(chapter_b)
    db_session.refresh(chapter_c)
    assert chapter_a.status == "REVIEW"
    assert chapter_b.status == "REVIEW"
    assert chapter_c.status == "PUBLISHED"  # untouched -- not a valid REVIEW source


def test_bulk_chapter_status_is_super_admin_only(client, db_session):
    _make_chapter(db_session, "bulkstatus04", status="DRAFT")
    _make_school_admin(db_session, "admin-bulkstatus04@example.com", "Bulk Status Test School")
    csrf = _login(client, "admin-bulkstatus04@example.com")

    response = client.post(
        "/api/curriculum-admin/chapters/bulk-status",
        json={"status": "REVIEW"},
        headers=csrf,
    )
    assert response.status_code == 403


# --- SchoolCurriculumMap ---------------------------------------------------


def test_admin_can_map_published_chapter_into_own_school(client, db_session):
    chapter, board_course = _make_chapter(db_session, "map01", status="PUBLISHED")
    _admin_user, school = _make_school_admin(db_session, "admin-map01@example.com", "Map Test School One")
    csrf = _login(client, "admin-map01@example.com")

    create_response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={
            "boardCourseId": board_course.id,
            "chapterId": chapter.id,
            "className": "5",
            "sequence": 1,
        },
        headers=csrf,
    )
    assert create_response.status_code == 200
    body = create_response.json()
    assert body["schoolId"] == school.id
    assert "section" not in body
    mapping_id = body["id"]

    list_response = client.get("/api/curriculum-admin/school-curriculum-maps")
    assert list_response.status_code == 200
    assert len(list_response.json()["schoolCurriculumMaps"]) == 1

    dupe_response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": "5"},
        headers=csrf,
    )
    assert dupe_response.status_code == 409
    assert dupe_response.json()["detail"]["code"] == "ALREADY_MAPPED"

    reschedule_response = client.patch(
        f"/api/curriculum-admin/school-curriculum-maps/{mapping_id}",
        json={"plannedStartDate": "2026-09-01", "plannedEndDate": "2026-09-20"},
        headers=csrf,
    )
    assert reschedule_response.status_code == 200
    rescheduled = reschedule_response.json()
    assert rescheduled["plannedStartDate"] == "2026-09-01"
    assert rescheduled["plannedEndDate"] == "2026-09-20"

    delete_response = client.delete(f"/api/curriculum-admin/school-curriculum-maps/{mapping_id}", headers=csrf)
    assert delete_response.status_code == 200
    assert db_session.query(SchoolCurriculumMap).filter(SchoolCurriculumMap.id == mapping_id).first() is None


def test_a_calendar_entry_stores_its_class_as_the_code_whatever_is_sent(client, db_session):
    """The class is the class level's code ("5"), which is what a student's
    class, an assignment and the teacher's Assign screen all use. The map
    form used to send the display name ("Class 5"); stored like that, the
    entry read "Class Class 5", matched none of a teacher's sections, and
    sat beside a second entry for the same chapter and class stored as "5"."""
    chapter, board_course = _make_chapter(db_session, "mapcls", status="PUBLISHED")
    _make_school_admin(db_session, "admin-mapcls@example.com", "Map Class Code School")
    csrf = _login(client, "admin-mapcls@example.com")
    level = db_session.get(ClassLevel, board_course.class_level_id)
    assert level.display_name and level.display_name != level.code

    by_name = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": f"  {level.display_name.upper()} "},
        headers=csrf,
    )
    assert by_name.status_code == 200, by_name.text
    assert by_name.json()["className"] == level.code

    # The same class by its code is the same entry, not a second one.
    by_code = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": level.code},
        headers=csrf,
    )
    assert by_code.status_code == 409 and by_code.json()["detail"]["code"] == "ALREADY_MAPPED"
    for asked in (level.code, level.display_name):
        listed = client.get("/api/curriculum-admin/school-curriculum-maps", params={"className": asked})
        assert [m["className"] for m in listed.json()["schoolCurriculumMaps"]] == [level.code], asked

    # A label that is no class level's name is the school's own, kept as typed.
    own_label = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": "5 Bridge"},
        headers=csrf,
    )
    assert own_label.status_code == 200 and own_label.json()["className"] == "5 Bridge"


def test_teacher_can_read_but_not_write_own_school_curriculum_map(client, db_session):
    """20 Aug 2026, Phase 3 frontend: a teacher needs a read-only way to see
    which chapters are mapped into their own school's calendar, to pick
    something to assign practice from -- see
    _resolve_school_id_for_read's docstring in routes_curriculum_admin.py."""
    chapter, board_course = _make_chapter(db_session, "map20", status="PUBLISHED")
    _admin_user, school = _make_school_admin(db_session, "admin-map20@example.com", "Map Test School Twenty")
    admin_csrf = _login(client, "admin-map20@example.com")
    create_response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": "5"},
        headers=admin_csrf,
    )
    assert create_response.status_code == 200

    teacher_user = User(
        full_name="Map Teacher", email="teacher-map20@example.com", password_hash=hash_password(PASSWORD), role="TEACHER",
    )
    db_session.add(teacher_user)
    db_session.flush()
    db_session.add(Teacher(user_id=teacher_user.id, school_id=school.id, teacher_code="TCH-MAP20"))
    db_session.commit()

    client.cookies.clear()
    _login(client, "teacher-map20@example.com")

    list_response = client.get("/api/curriculum-admin/school-curriculum-maps")
    assert list_response.status_code == 200
    [mapping] = list_response.json()["schoolCurriculumMaps"]
    assert mapping["chapterId"] == chapter.id
    assert mapping["chapterTitle"] == chapter.title
    assert mapping["chapterCode"] == chapter.code
    assert mapping["chapterStatus"] == "PUBLISHED"

    # Read-only: a teacher still can't create/reschedule/delete a mapping.
    write_response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": "6"},
        headers={"x-csrf-token": client.cookies.get("se_csrf")},
    )
    assert write_response.status_code == 403


def test_teacher_cannot_read_another_schools_curriculum_map(client, db_session):
    chapter, board_course = _make_chapter(db_session, "map21", status="PUBLISHED")
    _admin_user, school = _make_school_admin(db_session, "admin-map21@example.com", "Map Test School TwentyOne")
    admin_csrf = _login(client, "admin-map21@example.com")
    client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": "5"},
        headers=admin_csrf,
    )

    other_school = School(name="Map Test School TwentyOne Sibling", board="CBSE", city="Bengaluru")
    db_session.add(other_school)
    db_session.flush()
    teacher_user = User(
        full_name="Other Map Teacher", email="teacher-map21-other@example.com", password_hash=hash_password(PASSWORD), role="TEACHER",
    )
    db_session.add(teacher_user)
    db_session.flush()
    db_session.add(Teacher(user_id=teacher_user.id, school_id=other_school.id, teacher_code="TCH-MAP21"))
    db_session.commit()

    client.cookies.clear()
    _login(client, "teacher-map21-other@example.com")
    response = client.get(
        "/api/curriculum-admin/school-curriculum-maps", params={"schoolId": school.id}
    )
    # A-022 (2 Dec 2026): another school reads exactly like a made-up id.
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["message"] == "That school couldn't be found."


def test_admin_cannot_map_curriculum_for_another_school(client, db_session):
    chapter, board_course = _make_chapter(db_session, "map02", status="PUBLISHED")
    _make_school_admin(db_session, "admin-map02@example.com", "Map Test School Two")
    _, other_school = _make_school_admin(db_session, "admin-map02-other@example.com", "Map Test School Three")
    csrf = _login(client, "admin-map02@example.com")

    response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={
            "schoolId": other_school.id,
            "boardCourseId": board_course.id,
            "chapterId": chapter.id,
            "className": "5",
        },
        headers=csrf,
    )
    # A-022 (2 Dec 2026): another school reads exactly like a made-up id.
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["message"] == "That school couldn't be found."


def test_cannot_map_unpublished_chapter(client, db_session):
    chapter, board_course = _make_chapter(db_session, "map03", status="DRAFT")
    _make_school_admin(db_session, "admin-map03@example.com", "Map Test School Four")
    csrf = _login(client, "admin-map03@example.com")

    response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": "5"},
        headers=csrf,
    )
    # NEW-G6-1 (Phase 4 Batch 3): a school's admin is told it can't be
    # found, as for a made-up id; only a Super Admin hears why (409).
    assert response.status_code == 404
    assert response.json()["detail"]["message"] == "That chapter couldn't be found. It may have been removed."


def test_super_admin_can_map_for_any_school_with_explicit_school_id(client, db_session):
    chapter, board_course = _make_chapter(db_session, "map04", status="PUBLISHED")
    school = School(name="Map Test School Five", board="CBSE", city="Bengaluru")
    db_session.add(school)
    db_session.commit()
    _make_super_admin(db_session, "sa-map04@example.com")
    csrf = _login(client, "sa-map04@example.com")

    response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={
            "schoolId": school.id,
            "boardCourseId": board_course.id,
            "chapterId": chapter.id,
            "className": "5",
        },
        headers=csrf,
    )
    assert response.status_code == 200
    assert response.json()["schoolId"] == school.id


def test_super_admin_mapping_without_school_id_is_rejected(client, db_session):
    chapter, board_course = _make_chapter(db_session, "map05", status="PUBLISHED")
    _make_super_admin(db_session, "sa-map05@example.com")
    csrf = _login(client, "sa-map05@example.com")

    response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": "5"},
        headers=csrf,
    )
    assert response.status_code == 422


def test_admin_can_reschedule_mapping_without_deleting_it(client, db_session):
    """The actual fix for "schedules slip because of holidays, elections,
    festivals, ..." (19 Aug 2026) -- a PATCH updates dates/teacher in place
    instead of forcing a delete-and-recreate."""
    chapter, board_course = _make_chapter(db_session, "map06", status="PUBLISHED")
    _make_school_admin(db_session, "admin-map06@example.com", "Map Test School Six")
    csrf = _login(client, "admin-map06@example.com")

    create_response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={
            "boardCourseId": board_course.id,
            "chapterId": chapter.id,
            "className": "6",
            "plannedStartDate": "2026-06-01",
            "plannedEndDate": "2026-06-15",
        },
        headers=csrf,
    )
    assert create_response.status_code == 200
    mapping_id = create_response.json()["id"]

    # Partial patch -- only plannedEndDate changes (e.g. exam week pushed the
    # end date out); everything else is left untouched.
    patch_response = client.patch(
        f"/api/curriculum-admin/school-curriculum-maps/{mapping_id}",
        json={"plannedEndDate": "2026-06-25"},
        headers=csrf,
    )
    assert patch_response.status_code == 200
    body = patch_response.json()
    assert body["plannedStartDate"] == "2026-06-01"
    assert body["plannedEndDate"] == "2026-06-25"

    # The mapping still exists as the same row (id unchanged), not recreated.
    list_response = client.get("/api/curriculum-admin/school-curriculum-maps")
    ids = [m["id"] for m in list_response.json()["schoolCurriculumMaps"]]
    assert ids.count(mapping_id) == 1


def test_admin_cannot_reschedule_mapping_for_another_school(client, db_session):
    chapter, board_course = _make_chapter(db_session, "map07", status="PUBLISHED")
    _make_school_admin(db_session, "admin-map07@example.com", "Map Test School Seven")
    csrf_a = _login(client, "admin-map07@example.com")
    create_response = client.post(
        "/api/curriculum-admin/school-curriculum-maps",
        json={"boardCourseId": board_course.id, "chapterId": chapter.id, "className": "7"},
        headers=csrf_a,
    )
    mapping_id = create_response.json()["id"]

    _make_school_admin(db_session, "admin-map07-other@example.com", "Map Test School Eight")
    csrf_b = _login(client, "admin-map07-other@example.com")
    response = client.patch(
        f"/api/curriculum-admin/school-curriculum-maps/{mapping_id}",
        json={"plannedEndDate": "2026-07-01"},
        headers=csrf_b,
    )
    # A-022 (2 Dec 2026): another school's calendar entry reads exactly like
    # a made-up one.
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["message"] == (
        "That chapter is no longer in this school's calendar. It may have been removed."
    )


def test_list_boards_and_disciplines(client, db_session):
    """Powers the Board / Subject cascading filter dropdowns (19 Aug 2026)."""
    _make_chapter(db_session, "lookup01", status="PUBLISHED")  # ensures CBSE + Mathematics exist
    _make_school_admin(db_session, "admin-lookup01@example.com", "Lookup Test School")
    csrf = _login(client, "admin-lookup01@example.com")

    boards_response = client.get("/api/curriculum-admin/boards", headers=csrf)
    assert boards_response.status_code == 200
    boards = boards_response.json()["boards"]
    assert any(b["code"] == "CBSE" for b in boards)

    disciplines_response = client.get("/api/curriculum-admin/disciplines", headers=csrf)
    assert disciplines_response.status_code == 200
    disciplines = disciplines_response.json()["disciplines"]
    assert any(d["code"] == "MATHEMATICS" for d in disciplines)


def test_chapters_and_board_courses_filter_by_board_and_class(client, db_session):
    chapter, board_course = _make_chapter(db_session, "lookup02", status="PUBLISHED")
    _make_super_admin(db_session, "sa-lookup02@example.com")
    csrf = _login(client, "sa-lookup02@example.com")

    board = db_session.query(Board).filter(Board.code == "CBSE").first()
    class_level = db_session.query(ClassLevel).filter(ClassLevel.code == "5").first()

    chapters_response = client.get(
        "/api/curriculum-admin/chapters",
        params={"board_id": board.id, "class_level_id": class_level.id},
        headers=csrf,
    )
    assert chapters_response.status_code == 200
    assert any(c["id"] == chapter.id for c in chapters_response.json()["chapters"])

    # A different (nonexistent) class filters it out.
    empty_response = client.get(
        "/api/curriculum-admin/chapters",
        params={"board_id": board.id, "class_level_id": "not-a-real-class-level"},
        headers=csrf,
    )
    assert empty_response.status_code == 200
    assert empty_response.json()["chapters"] == []

    board_courses_response = client.get(
        "/api/curriculum-admin/board-courses",
        params={"board_id": board.id, "class_level_id": class_level.id},
        headers=csrf,
    )
    assert board_courses_response.status_code == 200
    assert any(bc["id"] == board_course.id for bc in board_courses_response.json()["boardCourses"])


# --- Chapter identity scoping (board_course + discipline + curriculum
# version + code -- 18 Aug 2026, fixes the latent "chapter codes restart
# every class" collision, see Chapter model docstring and migration
# 7b3d4c9a1f06) --------------------------------------------------------


def _make_class_6_board_course(db):
    """A second, distinct class -- deliberately reuses the SAME board and
    discipline as _get_or_create_board_course's Class 5 Mathematics, since
    the whole point of this scoping fix is that identical subject +
    identical chapter code ("CH01" etc, numbering restarts every class)
    must still not collide once the class differs."""
    board_course, discipline, curriculum_version = _get_or_create_board_course(db)
    board = db.query(Board).filter(Board.id == board_course.board_id).first()

    class_level = db.query(ClassLevel).filter(ClassLevel.code == "6").first()
    if not class_level:
        class_level = ClassLevel(code="6", display_name="Class 6", display_order=6)
        db.add(class_level)
        db.flush()

    class_6_course = (
        db.query(BoardCourse)
        .filter(
            BoardCourse.board_id == board.id,
            BoardCourse.class_level_id == class_level.id,
            BoardCourse.code == "MATHEMATICS",
        )
        .first()
    )
    if not class_6_course:
        class_6_course = BoardCourse(
            board_id=board.id, class_level_id=class_level.id, code="MATHEMATICS",
            display_name="Mathematics", status="DRAFT",
        )
        db.add(class_6_course)
        db.flush()
    db.commit()
    return class_6_course, discipline, curriculum_version


def test_same_chapter_code_across_different_classes_does_not_collide(db_session):
    """The actual bug this scoping fix closes: real chapter numbering
    restarts at CH01 every class, and before board_course_id was part of a
    chapter's identity, a second class's CH01 would have silently collided
    with an existing one's under the old (discipline_id, code) constraint."""
    class_5_course, discipline, curriculum_version = _get_or_create_board_course(db_session)
    class_6_course, _, _ = _make_class_6_board_course(db_session)

    class_5_ch01 = Chapter(
        discipline_id=discipline.id, board_course_id=class_5_course.id, curriculum_version_id=curriculum_version.id,
        code="CH-IDENTITY-01", chapter_no=1, title="Class 5 Chapter 1", status="DRAFT",
    )
    class_6_ch01 = Chapter(
        discipline_id=discipline.id, board_course_id=class_6_course.id, curriculum_version_id=curriculum_version.id,
        code="CH-IDENTITY-01", chapter_no=1, title="Class 6 Chapter 1", status="DRAFT",
    )
    db_session.add_all([class_5_ch01, class_6_ch01])
    db_session.commit()  # must not raise

    assert class_5_ch01.id != class_6_ch01.id


def test_true_duplicate_chapter_identity_is_rejected_at_db_level(db_session):
    """Same board_course + discipline + curriculum_version + code IS a real
    collision and must still be rejected -- this scoping fix widens what
    counts as a distinct chapter, it doesn't remove the uniqueness
    guarantee entirely."""
    board_course, discipline, curriculum_version = _get_or_create_board_course(db_session)
    first = Chapter(
        discipline_id=discipline.id, board_course_id=board_course.id, curriculum_version_id=curriculum_version.id,
        code="CH-IDENTITY-DUP", chapter_no=901, title="First", status="DRAFT",
    )
    db_session.add(first)
    db_session.commit()

    duplicate = Chapter(
        discipline_id=discipline.id, board_course_id=board_course.id, curriculum_version_id=curriculum_version.id,
        code="CH-IDENTITY-DUP", chapter_no=901, title="Duplicate", status="DRAFT",
    )
    db_session.add(duplicate)
    try:
        with pytest.raises(IntegrityError):
            db_session.commit()
    finally:
        db_session.rollback()


# --- CurriculumVersion (syllabus edition/year) management ------------------


def test_super_admin_can_list_create_and_publish_curriculum_version(client, db_session):
    board = db_session.query(Board).filter(Board.code == "CBSE").first()
    if not board:
        board = Board(code="CBSE", display_name="CBSE")
        db_session.add(board)
        db_session.commit()
    _make_super_admin(db_session, "sa-cv01@example.com")
    csrf = _login(client, "sa-cv01@example.com")

    create_response = client.post(
        "/api/curriculum-admin/curriculum-versions",
        json={"boardId": board.id, "code": "2027-28-cv01", "label": "2027-28 edition"},
        headers=csrf,
    )
    assert create_response.status_code == 200
    body = create_response.json()
    assert body["status"] == "DRAFT"
    version_id = body["id"]

    list_response = client.get("/api/curriculum-admin/curriculum-versions", params={"board_id": board.id})
    assert list_response.status_code == 200
    codes = [v["code"] for v in list_response.json()["curriculumVersions"]]
    assert "2027-28-cv01" in codes

    review_response = client.patch(
        f"/api/curriculum-admin/curriculum-versions/{version_id}/status", json={"status": "REVIEW"}, headers=csrf
    )
    assert review_response.status_code == 200
    publish_response = client.patch(
        f"/api/curriculum-admin/curriculum-versions/{version_id}/status", json={"status": "PUBLISHED"}, headers=csrf
    )
    assert publish_response.status_code == 200
    assert publish_response.json()["status"] == "PUBLISHED"

    bad_response = client.patch(
        f"/api/curriculum-admin/curriculum-versions/{version_id}/status", json={"status": "DRAFT"}, headers=csrf
    )
    assert bad_response.status_code == 409


def test_curriculum_version_creation_is_super_admin_only(client, db_session):
    board = db_session.query(Board).filter(Board.code == "CBSE").first()
    if not board:
        board = Board(code="CBSE", display_name="CBSE")
        db_session.add(board)
        db_session.commit()
    _make_school_admin(db_session, "admin-cv02@example.com", "CV Test School")
    csrf = _login(client, "admin-cv02@example.com")

    response = client.post(
        "/api/curriculum-admin/curriculum-versions",
        json={"boardId": board.id, "code": "2027-28-cv02", "label": "2027-28 edition"},
        headers=csrf,
    )
    assert response.status_code == 403

    # Read access is still fine for ADMIN.
    list_response = client.get("/api/curriculum-admin/curriculum-versions")
    assert list_response.status_code == 200


def test_school_admin_cannot_see_chapter_from_unpublished_curriculum_version(client, db_session):
    """A chapter can individually be status=PUBLISHED while its whole
    syllabus edition is still being prepared (DRAFT/REVIEW) ahead of a
    future rollout -- a school ADMIN must not see or map into it before the
    platform owner actually releases that edition, even though the chapter
    itself looks ready."""
    board_course, discipline, _ = _get_or_create_board_course(db_session)
    board = db_session.query(Board).filter(Board.id == board_course.board_id).first()
    draft_edition = CurriculumVersion(
        board_id=board.id, code="2028-29-unreleased", label="2028-29 (not yet released)", status="DRAFT",
    )
    db_session.add(draft_edition)
    db_session.flush()

    chapter = Chapter(
        discipline_id=discipline.id, board_course_id=board_course.id, curriculum_version_id=draft_edition.id,
        code="CH-ADMIN-futureed01", chapter_no=902, title="Future Edition Chapter", status="PUBLISHED",
    )
    db_session.add(chapter)
    db_session.commit()
    db_session.refresh(chapter)

    _make_school_admin(db_session, "admin-futureed01@example.com", "Future Edition Test School")
    _login(client, "admin-futureed01@example.com")

    list_response = client.get("/api/curriculum-admin/chapters")
    assert list_response.status_code == 200
    codes = [c["code"] for c in list_response.json()["chapters"]]
    assert "CH-ADMIN-futureed01" not in codes

    detail_response = client.get(f"/api/curriculum-admin/chapters/{chapter.id}")
    assert detail_response.status_code == 404


def test_chapter_summary_exposes_board_course_and_curriculum_version_ids(client, db_session):
    chapter, board_course = _make_chapter(db_session, "fields01", status="DRAFT")
    _make_super_admin(db_session, "sa-fields01@example.com")
    _login(client, "sa-fields01@example.com")

    response = client.get(f"/api/curriculum-admin/chapters/{chapter.id}")
    assert response.status_code == 200
    body = response.json()
    assert body["boardCourseId"] == board_course.id
    assert body["curriculumVersionId"] == chapter.curriculum_version_id


# --- Marking settings for measured answers (Phase 4, #164) -------------------


def _numeric_question(db, chapter, suffix: str, **fields) -> Question:
    lesson, _ = _add_lesson_with_question(db, chapter, suffix)
    question = Question(
        concept_lesson_id=lesson.id,
        code=f"QN-{suffix}",
        question_type="Numeric Entry",
        stem="A packet weighs 250 grams. How many grams in 2 packets?",
        correct_answer="500",
        marks=2,
        status="DRAFT",
        **fields,
    )
    db.add(question)
    db.commit()
    db.refresh(question)
    return question


def test_question_detail_shows_marking_settings_and_notes(client, db_session):
    chapter, _ = _make_chapter(db_session, "mark01")
    question = _numeric_question(db_session, chapter, "mark01", response_format="Integer; unit stated in question")
    _make_super_admin(db_session, "sa-mark01@example.com")
    _login(client, "sa-mark01@example.com")

    body = client.get(f"/api/curriculum-admin/concept-lessons/{question.concept_lesson_id}/questions").json()
    detail = next(q for q in body["questions"] if q["code"] == "QN-mark01")
    assert detail["unitRule"] is None and detail["effectiveUnitRule"] == "STATED"
    assert detail["answerUnit"] is None and detail["allowUnitConversion"] is False
    # "How many grams ...?": the unit is read from the question (13 Oct 2026).
    assert (detail["effectiveAnswerUnit"], detail["effectiveAnswerUnitLabel"], detail["answerUnitSource"]) == ("g", "grams", "QUESTION")
    assert detail["markingNotes"] == [
        "Answer unit read from the question (grams). Record it to confirm, or record another unit to replace it."
    ]
    # Advice only: a missing unit is not a quality flag (flags stop bulk approval).
    assert not any("unit" in flag.lower() for flag in detail["qualityFlags"])

    units_list = client.get("/api/curriculum-admin/marking-units").json()["units"]
    assert {"code": "g", "kind": "mass", "label": "grams", "singular": "gram"} in units_list


def test_super_admin_sets_marking_and_it_is_audited(client, db_session):
    from app.models import AuditLog

    chapter, _ = _make_chapter(db_session, "mark02")
    question = _numeric_question(db_session, chapter, "mark02")
    _make_super_admin(db_session, "sa-mark02@example.com")
    csrf = _login(client, "sa-mark02@example.com")
    url = f"/api/curriculum-admin/questions/{question.id}/marking"

    response = client.patch(
        url,
        json={"answerUnit": "grams", "unitRule": "Required", "allowUnitConversion": "Yes", "numericTolerance": "0.50", "decimalPlaces": 1, "unitMark": "1"},
        headers=csrf,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["answerUnit"], body["answerUnitLabel"], body["unitRule"]) == ("g", "grams", "REQUIRED")
    assert (body["allowUnitConversion"], body["numericTolerance"], body["decimalPlaces"], body["unitMark"]) == (True, "0.5", 1, 1)
    assert body["markingNotes"] == []

    audit = db_session.query(AuditLog).filter(AuditLog.event_type == "curriculum.question.marking_changed").all()
    entry = next(a for a in audit if question.id in a.event_data_json)
    assert '"answer_unit": {"from": null, "to": "g"}' in entry.event_data_json

    # Only what is sent changes; null clears.
    cleared = client.patch(url, json={"numericTolerance": None}, headers=csrf).json()
    assert cleared["numericTolerance"] is None and cleared["answerUnit"] == "g"

    # Marking follows the new settings straight away.
    from app.services.learning_service import grade_answer_detail

    db_session.refresh(question)
    assert grade_answer_detail(question, "500 g").score == 2
    assert grade_answer_detail(question, "500").note == "UNIT_MISSING"


def test_bad_marking_values_are_refused_in_words(client, db_session):
    chapter, _ = _make_chapter(db_session, "mark03")
    question = _numeric_question(db_session, chapter, "mark03")
    _make_super_admin(db_session, "sa-mark03@example.com")
    csrf = _login(client, "sa-mark03@example.com")
    url = f"/api/curriculum-admin/questions/{question.id}/marking"

    bad = client.patch(url, json={"answerUnit": "furlongs", "decimalPlaces": 9}, headers=csrf)
    assert bad.status_code == 422
    detail = bad.json()["detail"]
    assert detail["code"] == "INVALID_MARKING"
    assert "is not one of the units marking knows" in detail["message"]
    assert "Decimal Places must be a whole number from 0 to 6." in detail["message"]
    assert [f["field"] for f in detail["details"]["fields"]] == ["answerUnit", "decimalPlaces"]
    db_session.refresh(question)
    assert question.answer_unit is None and question.decimal_places is None  # nothing half-applied

    assert client.patch(url, json={}, headers=csrf).status_code == 422
    assert client.patch("/api/curriculum-admin/questions/nope/marking", json={"unitRule": "None"}, headers=csrf).status_code == 404


def test_only_a_super_admin_can_change_marking(client, db_session):
    chapter, _ = _make_chapter(db_session, "mark04", status="PUBLISHED")
    question = _numeric_question(db_session, chapter, "mark04")
    _make_school_admin(db_session, "admin-mark04@example.com", "Marking Test School")
    csrf = _login(client, "admin-mark04@example.com")
    response = client.patch(f"/api/curriculum-admin/questions/{question.id}/marking", json={"unitRule": "Required"}, headers=csrf)
    assert response.status_code == 403
    db_session.refresh(question)
    assert question.unit_rule is None


def test_review_progress_for_the_super_admin_only(client, db_session):
    """#212: the chapter list and a chapter's lessons say how far their
    questions are through review; a school's admin is not given it."""
    chapter, _ = _make_chapter(db_session, "prog01", status="PUBLISHED")
    lesson_a, _q = _add_lesson_with_question(db_session, chapter, "prog01a", lesson_status="PUBLISHED", question_status="APPROVED")
    lesson_b, q_b = _add_lesson_with_question(db_session, chapter, "prog01b", question_status="SME_REVIEW")
    q_b.quality_status = "FLAGGED"
    _q.quality_status = "FLAGGED"  # flagged, but approved after reading: decided, so not counted
    db_session.add(
        Question(concept_lesson_id=lesson_b.id, code="Q-prog01c", question_type="Single Select", stem="1 + 1 = ?", correct_answer="2", status="PUBLISHED")
    )
    db_session.commit()
    _make_super_admin(db_session, "sa-prog01@example.com")
    _login(client, "sa-prog01@example.com")

    row = next(c for c in client.get("/api/curriculum-admin/chapters").json()["chapters"] if c["id"] == chapter.id)
    assert (row["approvedQuestionCount"], row["flaggedQuestionCount"], row["publishedLessonCount"]) == (2, 1, 1)
    lessons = {l["id"]: l["review"] for l in client.get(f"/api/curriculum-admin/chapters/{chapter.id}").json()["conceptLessons"]}
    assert lessons[lesson_a.id] == {"approved": 1, "inReview": 0, "flagged": 0}
    assert lessons[lesson_b.id] == {"approved": 1, "inReview": 1, "flagged": 1}

    from app.main import app

    with TestClient(app) as other:
        _make_school_admin(db_session, "admin-prog01@example.com", "Progress Test School")
        _login(other, "admin-prog01@example.com")
        row = next(c for c in other.get("/api/curriculum-admin/chapters").json()["chapters"] if c["id"] == chapter.id)
        assert "approvedQuestionCount" not in row
        detail = other.get(f"/api/curriculum-admin/chapters/{chapter.id}").json()
        assert all("review" not in l for l in detail["conceptLessons"])


# --- A-001: a published set never takes in an unreviewed question ---------
# The audit of 22 Nov 2026 reproduced this: a published set that nobody had
# been assigned yet took in a Draft, quality-FLAGGED question when its chapter
# was approved and published again, and stayed published, so a teacher could
# assign unreviewed content to a class. These three tests are that
# reproduction, inverted, plus the two behaviours the fix must not break.


def _published_set_with_one_approved_question(db, suffix: str, code: str = "CH77-P01"):
    """A published chapter holding one published, unassigned practice set
    with a single approved question -- the state the audit started from."""
    from app.models import LearningActivity, LearningActivityQuestion

    chapter, _ = _make_chapter(db, suffix, status="PUBLISHED")
    lesson = ConceptLesson(chapter_id=chapter.id, code=f"SKL-{suffix}", title=f"Skill {suffix}", status="PUBLISHED")
    db.add(lesson)
    db.commit()
    db.refresh(lesson)
    approved = _add_question(
        db, lesson, f"Q-{suffix}-A", stem="Round 6,849 to the nearest 10.",
        correct_answer="6850", status="APPROVED", assignment_code=code,
    )
    activity = LearningActivity(
        chapter_id=chapter.id, concept_lesson_id=lesson.id, activity_type="CORE_PRACTICE",
        title=f"Skill {suffix} - Core Practice", sequence=1, status="PUBLISHED", source_assignment_code=code,
    )
    db.add(activity)
    db.flush()
    db.add(LearningActivityQuestion(learning_activity_id=activity.id, question_id=approved.id, sequence=1))
    db.commit()
    db.refresh(activity)
    return chapter, lesson, activity, approved


def _question_codes_in(db, activity_id: str) -> dict[str, str]:
    from app.models import LearningActivityQuestion

    rows = (
        db.query(Question)
        .join(LearningActivityQuestion, LearningActivityQuestion.question_id == Question.id)
        .filter(LearningActivityQuestion.learning_activity_id == activity_id)
        .all()
    )
    return {q.code: q.status for q in rows}


def test_published_set_refuses_a_flagged_draft_question_then_takes_it_once_approved(client, db_session):
    from app.models import LearningActivity

    chapter, lesson, activity, _ = _published_set_with_one_approved_question(db_session, "topup01")
    # A new question arrives later under the same set code, and the quality
    # checks flag it -- so no human has cleared it.
    held = _add_question(
        db_session, lesson, "Q-topup01-B", stem="Round 6,851 to the nearest 10.",
        correct_answer="9999", status="DRAFT", quality_status="FLAGGED", assignment_code="CH77-P01",
    )
    _make_super_admin(db_session, "sa-topup01@example.com")
    csrf = _login(client, "sa-topup01@example.com")

    r = client.post("/api/curriculum-admin/chapters/approve-and-publish", json={"chapterIds": [chapter.id]}, headers=csrf)
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert _question_codes_in(db_session, activity.id) == {"Q-topup01-A": "APPROVED"}
    assert db_session.get(LearningActivity, activity.id).status == "PUBLISHED"
    assert db_session.get(Question, held.id).status == "DRAFT"

    # Held back, not lost (#240): once the flag is cleared the same route
    # approves it and the next top-up puts it in the set. The approval
    # happens earlier in this very request, with autoflush off, so this also
    # proves the filter reads the live object rather than the stored row.
    held_again = db_session.get(Question, held.id)
    held_again.quality_status = "VERIFIED"
    db_session.commit()
    r2 = client.post("/api/curriculum-admin/chapters/approve-and-publish", json={"chapterIds": [chapter.id]}, headers=csrf)
    assert r2.status_code == 200, r2.text
    db_session.expire_all()
    assert _question_codes_in(db_session, activity.id) == {"Q-topup01-A": "APPROVED", "Q-topup01-B": "APPROVED"}
    assert db_session.get(LearningActivity, activity.id).status == "PUBLISHED"


def test_approve_and_publish_leaves_no_published_set_holding_an_unready_question(client, db_session):
    from app.models import LearningActivity, LearningActivityQuestion

    chapter, lesson, _, _ = _published_set_with_one_approved_question(db_session, "topup02", code="CH78-P01")
    _add_question(
        db_session, lesson, "Q-topup02-B", stem="Round 6,852 to the nearest 10.",
        correct_answer="6850", status="DRAFT", quality_status="FLAGGED", assignment_code="CH78-P01",
    )
    _make_super_admin(db_session, "sa-topup02@example.com")
    csrf = _login(client, "sa-topup02@example.com")

    assert client.post(
        "/api/curriculum-admin/chapters/approve-and-publish", json={"chapterIds": [chapter.id]}, headers=csrf
    ).status_code == 200
    db_session.expire_all()
    unready = (
        db_session.query(Question.code)
        .join(LearningActivityQuestion, LearningActivityQuestion.question_id == Question.id)
        .join(LearningActivity, LearningActivity.id == LearningActivityQuestion.learning_activity_id)
        .filter(
            LearningActivity.chapter_id == chapter.id,
            LearningActivity.status == "PUBLISHED",
            Question.status.notin_(("APPROVED", "PUBLISHED")),
        )
        .all()
    )
    assert unready == []


def test_approve_and_publish_builds_a_new_set_from_every_question_and_publishes_it(client, db_session):
    """The create branch, unchanged by A-001's fix: a set made from scratch
    takes every question of its group, and only its publish step checks
    readiness. (The top-up branch's draft behaviour is pinned by
    test_learning.py::test_a_draft_set_is_topped_up_with_unapproved_questions.)"""
    from app.models import LearningActivity

    chapter, _ = _make_chapter(db_session, "topup03", status="PUBLISHED")
    lesson = ConceptLesson(chapter_id=chapter.id, code="SKL-topup03", title="Skill topup03", status="PUBLISHED")
    db_session.add(lesson)
    db_session.commit()
    db_session.refresh(lesson)
    for code in ("Q-topup03-A", "Q-topup03-B"):
        _add_question(
            db_session, lesson, code, stem=f"Round 6,84{code[-1]} to the nearest 10.",
            correct_answer="6850", status="DRAFT", assignment_code="CH79-P01",
        )
    _make_super_admin(db_session, "sa-topup03@example.com")
    csrf = _login(client, "sa-topup03@example.com")

    assert client.post(
        "/api/curriculum-admin/chapters/approve-and-publish", json={"chapterIds": [chapter.id]}, headers=csrf
    ).status_code == 200
    db_session.expire_all()
    activity = (
        db_session.query(LearningActivity)
        .filter(LearningActivity.chapter_id == chapter.id, LearningActivity.source_assignment_code == "CH79-P01")
        .one()
    )
    # Both were approved by this request, so the set holds both and is live.
    assert sorted(_question_codes_in(db_session, activity.id)) == ["Q-topup03-A", "Q-topup03-B"]
    assert activity.status == "PUBLISHED"
