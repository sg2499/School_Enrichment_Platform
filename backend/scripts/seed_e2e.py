"""Seeds an EMPTY local database for the browser smoke tests (Phase 6 Batch 2E, P6-D4).

CI only (the `frontend-e2e-tests` job), or a developer's own machine. It writes
one test school, one published Class 5 Mathematics practice set, and, for each
Playwright project (chromium, firefox, webkit), its own people, so the three
browsers never touch each other's data:

- a teacher of their own section (5C, 5F or 5W);
- a second teacher with no section, for two people sharing one browser;
- a student with that section's practice open and not started;
- a second student whose attempt is submitted, with a written answer
  waiting for the teacher;
- a School Admin and a Super Admin, both with two-factor already set up.

Every password and two-factor secret is made fresh for the run and written to
the accounts file (E2E_ACCOUNTS_FILE, outside the repository), never to the
repository. A failed test's trace records what the browser typed, so CI's
uploaded traces can show them; that is harmless, because the accounts exist
only in the job's own database, which ends with the job. Nothing here is a
real account.

It refuses to run unless ENVIRONMENT=development, the database is on this
machine (localhost, 127.0.0.1 or SQLite) and the database has no school in it,
so it can never add accounts to a real database.

    cd backend
    ENVIRONMENT=development DATABASE_URL=postgresql://postgres:postgres@localhost:5432/krama_e2e \\
      E2E_ACCOUNTS_FILE=/tmp/e2e-accounts.json python scripts/seed_e2e.py

The database must already be migrated (`alembic upgrade head`).
"""
import json
import os
import secrets
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROJECTS = {"chromium": "C", "firefox": "F", "webkit": "W"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def refusal() -> str | None:
    """The reason this run must not write, or None."""
    if os.getenv("ENVIRONMENT", "production").lower() != "development":
        return "ENVIRONMENT is not development, so nothing was seeded. This script is for CI and local copies only."
    url = os.getenv("DATABASE_URL", "")
    if not url:
        return "DATABASE_URL is not set, so nothing was seeded."
    if not url.startswith("sqlite"):
        host = urlparse(url.replace("postgresql+psycopg2://", "postgresql://")).hostname or ""
        if host not in LOCAL_HOSTS:
            return f"The database is on {host or 'an unknown host'}, not this machine, so nothing was seeded."
    if not os.getenv("E2E_ACCOUNTS_FILE"):
        return "E2E_ACCOUNTS_FILE is not set, so there would be nowhere to write the test accounts. Nothing was seeded."
    return None


def main() -> int:
    reason = refusal()
    if reason:
        print(reason, file=sys.stderr)
        return 1

    import pyotp

    from app.core.security import hash_password
    from app.database import SessionLocal
    from app.models import (
        AssignmentTarget,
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
        Student,
        SubjectGroup,
        Teacher,
        User,
    )
    from app.services import learning_service, teacher_assignment_service

    db = SessionLocal()
    try:
        if db.query(School).count():
            print("This database already has a school in it, so nothing was seeded. Use an empty, migrated database.", file=sys.stderr)
            return 1

        board = db.query(Board).filter(Board.code == "CBSE").first() or Board(code="CBSE", display_name="CBSE")
        db.add(board)
        db.flush()
        level = db.query(ClassLevel).filter(ClassLevel.code == "5").first() or ClassLevel(code="5", display_name="Class 5", display_order=5)
        db.add(level)
        group = SubjectGroup(code="SCIENCE", display_name="Science Group")
        db.add(group)
        db.flush()
        discipline = Discipline(code="MATHEMATICS", display_name="Mathematics", subject_group_id=group.id)
        course = BoardCourse(board_id=board.id, class_level_id=level.id, code="CBSE-5-MATH", display_name="Mathematics", status="PUBLISHED")
        version = CurriculumVersion(board_id=board.id, code="E2E-CV", label="2026-27", status="PUBLISHED")
        db.add_all([discipline, course, version])
        db.flush()

        chapter = Chapter(
            discipline_id=discipline.id, board_course_id=course.id, curriculum_version_id=version.id,
            code="CH01", chapter_no=1, title="Numbers Up To Ten Lakh", status="PUBLISHED",
        )
        db.add(chapter)
        db.flush()
        lesson = ConceptLesson(chapter_id=chapter.id, code="E2E-C5-CH01-S01", title="Place Value", sequence=1, status="PUBLISHED")
        db.add(lesson)
        db.flush()
        questions = [
            dict(question_type="Single Select", stem="Which number is the greatest?", correct_answer="C",
                 option_a="45,678", option_b="45,876", option_c="54,678", option_d="54,587", marks=1, auto_gradable=True),
            dict(question_type="Numeric Entry", stem="Write the number that is 1,000 more than 98,250.", correct_answer="99250",
                 marks=1, auto_gradable=True),
            dict(question_type="Constructed Response",
                 stem="Riya says 3,05,000 is bigger than 3,50,000. Explain whether she is right, using place value.",
                 correct_answer="She is not right: 3,50,000 has 5 ten-thousands and 3,05,000 has none.",
                 teacher_note="1 mark for the ten-thousands digits, 1 for the conclusion.", marks=2, auto_gradable=False),
        ]
        for n, fields in enumerate(questions, start=1):
            db.add(Question(concept_lesson_id=lesson.id, code=f"E2E-C5-CH01-Q{n:03d}", assignment_code="CH01-P01", status="PUBLISHED", **fields))
        db.flush()

        school = School(name="Krama Smoke Test School", board="CBSE", city="Bengaluru", is_test=True)
        db.add(school)
        db.flush()
        db.add(SchoolCurriculumMap(school_id=school.id, chapter_id=chapter.id, board_course_id=course.id, class_name="5", sequence=1))
        db.commit()

        activities = learning_service.generate_activities_for_chapter(db, chapter, created_by_user_id=None)
        if len(activities) != 1:
            print(f"Expected one practice set, made {len(activities)}. Nothing else was seeded.", file=sys.stderr)
            return 1
        activity = activities[0]
        activity.status = "PUBLISHED"
        db.commit()

        def person(name: str, role: str, email: str | None = None, *, two_factor: bool = False) -> tuple[User, dict]:
            password = secrets.token_urlsafe(18)
            user = User(full_name=name, email=email, password_hash=hash_password(password), role=role)
            account = {"password": password}
            if two_factor:
                secret = pyotp.random_base32()
                user.totp_secret = secret
                user.totp_enabled = True
                account["totpSecret"] = secret
            db.add(user)
            db.flush()
            return user, account

        accounts: dict[str, dict] = {}
        for project, letter in PROJECTS.items():
            title = project.capitalize()
            section = letter

            teacher_user, teacher_account = person(f"Teacher {title}", "TEACHER")
            teacher = Teacher(user_id=teacher_user.id, school_id=school.id, teacher_code=f"TCH-E2E{letter}-0001")
            db.add(teacher)
            db.flush()
            teacher_account["identifier"] = teacher.teacher_code
            teacher_account["name"] = teacher_user.full_name

            other_user, other_account = person(f"Colleague {title}", "TEACHER")
            db.add(Teacher(user_id=other_user.id, school_id=school.id, teacher_code=f"TCH-E2E{letter}-0002"))
            other_account["identifier"] = f"TCH-E2E{letter}-0002"
            other_account["name"] = other_user.full_name

            students = {}
            for key, n in (("student", 1), ("submitted", 2)):
                user, account = person(f"Student {title} {n}", "STUDENT")
                student = Student(user_id=user.id, school_id=school.id, student_code=f"STU-E2E{letter}-{n:04d}", class_name="5", section=section)
                db.add(student)
                db.flush()
                account["identifier"] = student.student_code
                account["name"] = user.full_name
                students[key] = (student, account)
            db.commit()

            teacher_assignment_service.assign_teacher_to_section(
                db, school_id=school.id, teacher_id=teacher.id, class_level_id=level.id, section=section,
                board_course_id=course.id, start_date=date(2026, 4, 1), admin_user_id=None,
            )
            db.commit()
            assignment = learning_service.create_assignment(
                db, school=school, learning_activity=activity, assigned_by_user_id=teacher_user.id, class_name="5", section=section,
            )
            db.commit()

            # The second student has submitted, with a written answer the teacher's marking page must show.
            submitted, submitted_account = students["submitted"]
            target = (
                db.query(AssignmentTarget)
                .filter(AssignmentTarget.assignment_id == assignment.id, AssignmentTarget.student_id == submitted.id)
                .one()
            )
            attempt = learning_service.start_attempt(db, submitted, target.id)
            written = f"No, she is not right. 3,50,000 has 5 ten-thousands ({title} smoke test)."
            for link_question in _questions_of(db, activity):
                answer = {"Single Select": "C", "Numeric Entry": "99250"}.get(link_question.question_type, written)
                learning_service.save_answer(db, submitted, attempt.id, link_question.id, answer)
            learning_service.submit_attempt(db, submitted, attempt.id)
            db.commit()
            submitted_account["attemptId"] = attempt.id
            submitted_account["writtenAnswer"] = written

            admin_user, admin_account = person(f"Admin {title}", "ADMIN", f"admin-{project}@smoke.test", two_factor=True)
            db.add(SchoolAdmin(user_id=admin_user.id, school_id=school.id))
            admin_account["identifier"] = admin_user.email
            admin_account["name"] = admin_user.full_name
            super_user, super_account = person(f"Super {title}", "SUPER_ADMIN", f"super-{project}@smoke.test", two_factor=True)
            super_account["identifier"] = super_user.email
            super_account["name"] = super_user.full_name
            db.commit()

            accounts[project] = {
                "student": students["student"][1],
                "submitted": submitted_account,
                "teacher": teacher_account,
                "otherTeacher": other_account,
                "admin": admin_account,
                "superAdmin": super_account,
                "practiceTitle": activity.title,
            }

        path = Path(os.environ["E2E_ACCOUNTS_FILE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"projects": accounts}, indent=2))
        os.chmod(path, 0o600)
        print(f"Seeded {school.name} for {', '.join(PROJECTS)}; accounts written to {path}.")
        return 0
    finally:
        db.close()


def _questions_of(db, activity):
    from app.models import LearningActivityQuestion, Question

    return (
        db.query(Question)
        .join(LearningActivityQuestion, LearningActivityQuestion.question_id == Question.id)
        .filter(LearningActivityQuestion.learning_activity_id == activity.id)
        .order_by(Question.code)
        .all()
    )


if __name__ == "__main__":
    raise SystemExit(main())
