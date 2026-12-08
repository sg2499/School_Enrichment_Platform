"""scripts/remove_unused_people.py (#242): removes a school's never-used teachers
and students so its setup can be uploaded again, and refuses once anyone has
used Krama."""
import importlib
import sys

from app.models import AuditLog, Student, Teacher, User
from tests.test_learning import _login, _make_super_admin
from tests.test_school_setup import _post, _world, _xlsx


def _setup(client, db_session, sx):
    school, admin, _course = _world(db_session, sx)
    school.is_test = True   # the script touches only a marked test school (#251)
    _make_super_admin(db_session, f"rmv-{sx.lower()}")
    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    teachers = [("Neha Ban", "", "", "Mathematics", "5A")]
    students = [("Ananya Roy", 5, "A", 1), ("Kabir Mehta", 5, "A", 2)]
    r = _post(client, headers, "setup/import", _xlsx(teachers, students))
    assert r.status_code == 200, r.text
    # The test database is shared by the whole run: leave no import entry behind
    # for tests (test_school_setup) that count them.
    db_session.query(AuditLog).filter(AuditLog.event_type == "roster.school_setup_import").delete()
    db_session.commit()
    return school, admin


def _run(school_name, monkeypatch, apply=False, answer="YES", even_if_used=False, by=None):
    by = by or f"sa-rmv-{school_name.split()[-1].lower()}@example.com"
    monkeypatch.setattr(
        sys,
        "argv",
        ["remove_unused_people", "--school", school_name]
        + (["--even-if-used"] if even_if_used else [])
        + (["--by", by, "--apply"] if apply else []),
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": answer)
    return importlib.import_module("scripts.remove_unused_people").main()


def test_report_only_then_remove(client, db_session, monkeypatch, capsys):

    school, admin = _setup(client, db_session, "RMV1")
    db = db_session
    assert db.query(Student).filter(Student.school_id == school.id).count() == 2

    from app import database

    class _Keep:
        def __call__(self):
            return self
        def __getattr__(self, name):
            return getattr(db, name)
        def close(self):
            pass
    monkeypatch.setattr(database, "SessionLocal", _Keep())

    assert _run(school.name, monkeypatch) == 0
    assert "READ ONLY" in capsys.readouterr().out
    assert db.query(Student).filter(Student.school_id == school.id).count() == 2

    assert _run(school.name, monkeypatch, apply=True, answer="no") == 0
    assert db.query(Student).filter(Student.school_id == school.id).count() == 2

    assert _run(school.name, monkeypatch, apply=True) == 0
    assert db.query(Student).filter(Student.school_id == school.id).count() == 0
    assert db.query(Teacher).filter(Teacher.school_id == school.id).count() == 0
    assert db.query(User).filter(User.id == admin.id).first() is not None   # admins are never touched
    assert db.query(AuditLog).filter(AuditLog.event_type == "school.unused_people_removed").count() >= 1


def test_nobody_is_removed_once_someone_has_used_krama(client, db_session, monkeypatch, capsys):
    from datetime import datetime, timezone

    from app import database

    school, _admin = _setup(client, db_session, "RMV2")
    db = db_session
    one = db.query(User).join(Student, Student.user_id == User.id).filter(Student.school_id == school.id).first()
    one.last_active_at = datetime.now(timezone.utc)
    db.commit()

    class _Keep:
        def __call__(self):
            return self
        def __getattr__(self, name):
            return getattr(db, name)
        def close(self):
            pass
    monkeypatch.setattr(database, "SessionLocal", _Keep())

    assert _run(school.name, monkeypatch, apply=True) == 1
    assert "have used Krama" in capsys.readouterr().out
    assert db.query(Student).filter(Student.school_id == school.id).count() == 2

    # A test school can be emptied anyway, only on request.
    assert _run(school.name, monkeypatch, apply=True, even_if_used=True) == 0
    assert db.query(Student).filter(Student.school_id == school.id).count() == 0


# --- --codes: only the people listed (Phase 4 Batch 2 live check, 8 Dec 2026) -------------------


def _run_codes(school_name, monkeypatch, codes, *, expect=None, apply=False, even_if_used=False, answer="YES"):
    by = f"sa-rmv-{school_name.split()[-1].lower()}@example.com"
    argv = ["remove_unused_people", "--school", school_name, "--codes", codes]
    if expect is not None:
        argv += ["--expect", str(expect)]
    if even_if_used:
        argv.append("--even-if-used")
    if apply:
        argv += ["--by", by, "--apply"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr("builtins.input", lambda _prompt="": answer)
    return importlib.import_module("scripts.remove_unused_people").main()


def _keep(monkeypatch, db):
    from app import database

    class _Keep:
        def __call__(self):
            return self

        def __getattr__(self, name):
            return getattr(db, name)

        def close(self):
            pass

    monkeypatch.setattr(database, "SessionLocal", _Keep())


def _codes_world(client, db_session, sx):
    """Ananya (signed in) and Kabir from the workbook, plus two throwaway
    children: one never used, one whose code an admin changed (a changed
    password reads as used)."""
    from datetime import datetime, timezone

    from tests.test_p4b2_edit_person import _kid

    school, admin = _setup(client, db_session, sx)
    db = db_session
    ananya = db.query(Student).join(User, User.id == Student.user_id).filter(
        Student.school_id == school.id, User.full_name == "Ananya Roy").one()
    ananya.user.last_active_at = datetime.now(timezone.utc)
    fresh = _kid(db, school, f"{sx.lower()}-fresh", name="Check P4 Fresh")
    changed = _kid(db, school, f"{sx.lower()}-changed", name="Check P4 Code")
    changed.user.password_changed_at = datetime.now(timezone.utc)
    db.commit()
    return school, ananya, fresh, changed


def test_codes_removes_only_the_listed_people(client, db_session, monkeypatch, capsys):
    db = db_session
    school, ananya, fresh, changed = _codes_world(client, db_session, "RMV3")
    _keep(monkeypatch, db)
    codes = f"{fresh.student_code},{changed.student_code.lower()}"
    before = db.query(Student).filter(Student.school_id == school.id).count()

    # Read only: names each listed person and their state; Ananya, who has
    # signed in but is not listed, does not stop anything.
    assert _run_codes(school.name, monkeypatch, codes, expect=2) == 1
    out = capsys.readouterr().out
    assert "Check P4 Code has signed in or been given a new password." in out and "Ananya" not in out

    assert _run_codes(school.name, monkeypatch, codes, expect=2, even_if_used=True) == 0
    out = capsys.readouterr().out
    assert "Check P4 Fresh" in out and "Check P4 Code" in out and "READ ONLY" in out

    assert _run_codes(school.name, monkeypatch, codes, expect=2, even_if_used=True, apply=True) == 0
    assert db.query(Student).filter(Student.school_id == school.id).count() == before - 2
    assert db.get(Student, ananya.id) is not None
    assert db.query(Teacher).filter(Teacher.school_id == school.id).count() == 1


def test_codes_refuses_a_missing_code_or_a_wrong_count(client, db_session, monkeypatch, capsys):
    db = db_session
    school, _ananya, fresh, _changed = _codes_world(client, db_session, "RMV4")
    _keep(monkeypatch, db)
    before = db.query(Student).filter(Student.school_id == school.id).count()

    assert _run_codes(school.name, monkeypatch, f"{fresh.student_code},STU-NOPE-9999", expect=2,
                      even_if_used=True, apply=True) == 1
    assert "STU-NOPE-9999" in capsys.readouterr().out
    assert _run_codes(school.name, monkeypatch, fresh.student_code, expect=3, apply=True) == 1
    assert "expected 3" in capsys.readouterr().out
    assert _run_codes(school.name, monkeypatch, fresh.student_code, apply=True) == 1  # --expect is required
    assert "--expect" in capsys.readouterr().out
    assert db.query(Student).filter(Student.school_id == school.id).count() == before


def test_a_never_used_child_alone_needs_no_even_if_used(client, db_session, monkeypatch):
    db = db_session
    school, ananya, fresh, changed = _codes_world(client, db_session, "RMV5")
    fresh_id, changed_id, ananya_id, code = fresh.id, changed.id, ananya.id, fresh.student_code
    _keep(monkeypatch, db)
    assert _run_codes(school.name, monkeypatch, code, expect=1, apply=True) == 0
    db.expire_all()
    assert db.query(Student).filter(Student.id == fresh_id).first() is None
    assert db.query(Student).filter(Student.id.in_([changed_id, ananya_id])).count() == 2


def test_a_command_that_lost_its_codes_removes_nobody(client, db_session, monkeypatch, capsys):
    """--expect binds without --codes too: the whole school is not 2 people."""
    db = db_session
    school, _ananya, _fresh, _changed = _codes_world(client, db_session, "RMV6")
    _keep(monkeypatch, db)
    before = db.query(Student).filter(Student.school_id == school.id).count()
    by = f"sa-rmv-{school.name.split()[-1].lower()}@example.com"
    monkeypatch.setattr(sys, "argv", ["remove_unused_people", "--school", school.name, "--expect", "2",
                                      "--even-if-used", "--by", by, "--apply"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": "YES")
    assert importlib.import_module("scripts.remove_unused_people").main() == 1
    assert "expected 2" in capsys.readouterr().out
    assert db.query(Student).filter(Student.school_id == school.id).count() == before


def test_after_codes_it_does_not_point_at_the_schools_own_practice(client, db_session, monkeypatch, capsys):
    """Seen live (NEW-P4B2-9): after removing listed people it ended "Practice is
    still set ... Remove it per class and section", pointing at real practice."""
    from tests.test_learning import _published_single_activity
    import tests.test_learning as tl
    from app.services import learning_service

    tl._CHAPTER_NUM.setdefault("rmv7", 281)
    db = db_session
    school, _ananya, fresh, _changed = _codes_world(client, db_session, "RMV7")
    learning_service.create_assignment(db, school=school, learning_activity=_published_single_activity(db, "rmv7"),
                                       assigned_by_user_id=tl._assigner(db, school), class_name="5", section="A")
    _keep(monkeypatch, db)
    assert _run_codes(school.name, monkeypatch, fresh.student_code, expect=1, apply=True, even_if_used=True) == 0
    out = capsys.readouterr().out
    assert "removed 0 teachers and 1 students" in out
    assert "Practice is still set" not in out and "remove_test_assignments" not in out
