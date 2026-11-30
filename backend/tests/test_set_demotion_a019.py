"""A-019 (30 Nov 2026): a practice set that has been assigned -- to a class,
to one child, or taken up by a child as their own practice -- is never
demoted, and never takes new questions, whatever its status.

Until 30 Nov, check_set_sizes.py --demote and publish_courses.py set any
published set under the size floor back to Draft, assigned or not, and the
top-up froze a set only while it was published. A demoted set therefore took
every question in its group, approved or not, while whoever it had been
assigned to went on being served whatever was linked to it. Reproduced on
Postgres before the fix; production checked the same day: 0 exposed, 0
demoted under a class, 2 assigned CBSE 5 sets under the floor.
"""
import builtins
import json

from app.api import routes_curriculum_admin as admin
from app.models import Assignment, AuditLog, LearningActivity, LearningActivityQuestion, Question
from app.services import learning_service
from tests import test_learning as tl
from tests.test_publish_courses_script import _course, _run, script_db  # noqa: F401  (fixture)
from tests.test_repeats_and_day_sets import _q

AUDIT = "curriculum.sets.demoted_small"


def _give_to_a_class(db, activity, suffix, class_code):
    """A real assignment, through the one function that creates them."""
    school = tl._make_school(db, suffix)
    tl._make_sectioned_student(db, school, f"{suffix}-a", class_name=class_code, section="A")
    return learning_service.create_assignment(
        db, school=school, learning_activity=activity, assigned_by_user_id=tl._assigner(db, school),
        class_name=class_code, section="A")


def _two_small_published_sets(db, monkeypatch, suffix):
    """One chapter, two published day-sets of two questions each, under the floor."""
    chapter, (s1, s2) = _course(db, "CISCE", "7", suffix)
    for i, (lesson, form) in enumerate([(s1, "A"), (s2, "A"), (s1, "B"), (s2, "B")], start=1):
        _q(db, lesson, f"{suffix.upper()}-{i:03d}", f"What is {i} + {i}?", answer=str(2 * i),
           assignment=f"L01-D1{form}")
    db.commit()
    assert _run("publish_courses", ["--board", "CISCE", "--class-level", "7", "--min-set-size", "0",
                                    "--apply", "--yes"], monkeypatch) == 0
    db.expire_all()
    sets = {a.source_assignment_code: a for a in
            db.query(LearningActivity).filter(LearningActivity.chapter_id == chapter.id).all()}
    assert {code: a.status for code, a in sets.items()} == {"L01-D1A": "PUBLISHED", "L01-D1B": "PUBLISHED"}
    return chapter, sets["L01-D1A"], sets["L01-D1B"]


def _audit_rows(db, via, *set_ids):
    """This script's demotion records that mention any of these sets. The
    test database is shared across the suite and never rolled back, and
    check_set_sizes.py scans every course, so other tests' records and sets
    are visible here: every assertion is about this test's own sets."""
    rows = [json.loads(r.event_data_json) for r in db.query(AuditLog).filter_by(event_type=AUDIT).all()]
    def mentions(row):
        ids = {d["id"] for d in row["demoted"] + row["keptBecauseAssigned"]}
        return bool(ids & set(set_ids))
    return [r for r in rows if r["via"] == via and mentions(r)]


def test_publish_courses_never_demotes_a_set_a_class_has(script_db, monkeypatch, capsys):  # noqa: F811
    db = script_db
    _chapter, assigned, spare = _two_small_published_sets(db, monkeypatch, "a19p")
    _give_to_a_class(db, assigned, "a19p", "7")
    capsys.readouterr()

    assert _run("publish_courses", ["--board", "CISCE", "--class-level", "7", "--apply", "--yes"], monkeypatch) == 0
    out = capsys.readouterr().out
    db.expire_all()
    assert db.get(LearningActivity, assigned.id).status == "PUBLISHED", "assigned: never demoted"
    assert db.get(LearningActivity, spare.id).status == "DRAFT", "nobody has it: demoted as before"
    assert "KEPT PUBLISHED" in out and assigned.title in out

    [row] = _audit_rows(db, "publish_courses.py", assigned.id, spare.id)
    assert [d["id"] for d in row["demoted"]] == [spare.id]
    assert [d["id"] for d in row["keptBecauseAssigned"]] == [assigned.id]
    assert row["floor"] == 10 and row["demoted"][0]["questions"] == 2


def test_check_set_sizes_never_demotes_a_set_a_class_has(script_db, monkeypatch, capsys):  # noqa: F811
    db = script_db
    _chapter, assigned, spare = _two_small_published_sets(db, monkeypatch, "a19c")
    _give_to_a_class(db, assigned, "a19c", "7")
    capsys.readouterr()

    monkeypatch.setattr(builtins, "input", lambda _prompt="": "YES")
    assert _run("check_set_sizes", ["--demote"], monkeypatch) == 0
    out = capsys.readouterr().out
    db.expire_all()
    assert db.get(LearningActivity, assigned.id).status == "PUBLISHED"
    assert db.get(LearningActivity, spare.id).status == "DRAFT"
    kept_part = out.split("Kept published because they have been assigned")[1].split("Would be set back")[0]
    assert assigned.title in kept_part and spare.title not in kept_part

    [row] = _audit_rows(db, "check_set_sizes.py", assigned.id, spare.id)
    demoted = {d["id"] for d in row["demoted"]}
    kept = {d["id"] for d in row["keptBecauseAssigned"]}
    assert spare.id in demoted and assigned.id not in demoted
    assert assigned.id in kept and spare.id not in kept


def test_check_set_sizes_report_only_writes_nothing(script_db, monkeypatch, capsys):  # noqa: F811
    db = script_db
    _chapter, assigned, spare = _two_small_published_sets(db, monkeypatch, "a19r")
    _give_to_a_class(db, assigned, "a19r", "7")
    assert _run("check_set_sizes", [], monkeypatch) == 0
    db.expire_all()
    assert db.get(LearningActivity, spare.id).status == "PUBLISHED"
    assert db.get(LearningActivity, assigned.id).status == "PUBLISHED"
    assert _audit_rows(db, "check_set_sizes.py", assigned.id, spare.id) == []


# --- the freeze itself, for a set that is ALREADY demoted ------------------
#
# The scripts no longer demote an assigned set, but a set demoted before the
# fix -- or by any route added later -- must still take nothing. Production
# has none today; the rule has to hold anyway.

tl._CHAPTER_NUM["a19f"] = 95
tl._CHAPTER_NUM["a19g"] = 94


def _demoted_assigned_set(db, suffix):
    chapter, (skill,) = tl._make_chapter_with_skills(db, suffix, n_skills=1)
    for i in range(1, 10):
        tl._add_question(db, skill, f"{suffix.upper()}-P01-{i:02d}", assignment_code=tl._ac(suffix, "P01"))
    db.commit()
    [activity] = learning_service.generate_activities_for_chapter(db, chapter, created_by_user_id=None)
    tl._publish(db, activity)
    _give_to_a_class(db, activity, suffix, "5")
    activity.status = "DRAFT"  # exactly what both scripts did until 30 Nov
    db.commit()
    return chapter, skill, activity


def test_a_draft_question_cannot_enter_a_demoted_assigned_set_by_the_generate_route(db_session):
    db = db_session
    chapter, skill, activity = _demoted_assigned_set(db, "a19f")
    draft = tl._add_question(db, skill, "A19F-P01-10", assignment_code=tl._ac("a19f", "P01"))
    draft.status = "DRAFT"
    db.commit()

    learning_service.generate_activities_for_chapter(db, chapter, created_by_user_id=None)  # the generate route
    db.commit()
    assert db.query(LearningActivityQuestion).filter_by(question_id=draft.id).count() == 0
    assert "A19F-P01-10" not in [q.code for q in learning_service.servable_questions(db, activity.id)]
    assert len(learning_service.servable_questions(db, activity.id)) == 9, "the class's set is unchanged"


def test_a_flagged_question_cannot_enter_a_demoted_assigned_set_by_approve_and_publish(db_session):
    db = db_session
    chapter, skill, activity = _demoted_assigned_set(db, "a19g")
    flagged = tl._add_question(db, skill, "A19G-P01-10", assignment_code=tl._ac("a19g", "P01"))
    flagged.status, flagged.quality_status = "DRAFT", "FLAGGED"
    db.commit()
    sa = tl._make_super_admin(db, "a19g")

    # Approve and Publish's two steps, in the route's order
    questions = db.query(Question).filter(Question.concept_lesson_id == skill.id).all()
    approval = admin._bulk_approve_questions(db, questions, True, user=sa, request=None, scope={"t": "a19g"})
    assert approval["skippedFlaggedCount"] == 1
    admin._release_chapter_content(db, chapter, sa)
    db.commit()
    assert db.query(LearningActivityQuestion).filter_by(question_id=flagged.id).count() == 0
    assert "A19G-P01-10" not in [q.code for q in learning_service.servable_questions(db, activity.id)]

    # And what the set does at that publish: nothing was added, every question
    # in it is approved, so the publish step puts it back to Published --
    # restoring the set as it was assigned, exactly as it was.
    assert db.get(LearningActivity, activity.id).status == "PUBLISHED"
    assert len(learning_service.servable_questions(db, activity.id)) == 9


tl._CHAPTER_NUM["a19h"] = 93


def test_set_is_frozen_for_any_assignment_and_only_then(db_session):
    """Any assignment row counts, whatever its status: a closed or cancelled
    assignment still has children's attempts against the set, which must not
    change under them. A set nobody has been given is not frozen."""
    db = db_session
    _chapter, _skill, activity = _demoted_assigned_set(db, "a19h")
    for status in ("ACTIVE", "CLOSED", "CANCELLED"):
        for a in db.query(Assignment).filter_by(learning_activity_id=activity.id).all():
            a.status = status
        db.commit()
        assert learning_service.set_is_frozen(db, activity.id), status
    nobody = LearningActivity(chapter_id=activity.chapter_id, activity_type="CORE_PRACTICE",
                              title="Nobody has this", status="DRAFT")
    db.add(nobody)
    db.commit()
    assert not learning_service.set_is_frozen(db, nobody.id)


tl._CHAPTER_NUM["a19s"] = 92


def test_one_childs_self_practice_freezes_a_set_too(db_session):
    """Self-practice (`progress_service`) and Foundation Repair both create an
    Assignment for ONE child through `create_assignment`. A child part-way
    through a set on their own must not have it change under them, so their
    assignment freezes the set like a class's. This is also why the scripts'
    wording says "assigned", not "a class has been given"."""
    db = db_session
    chapter, (skill,) = tl._make_chapter_with_skills(db, "a19s", n_skills=1)
    for i in range(1, 10):
        tl._add_question(db, skill, f"A19S-P01-{i:02d}", assignment_code=tl._ac("a19s", "P01"))
    db.commit()
    [activity] = learning_service.generate_activities_for_chapter(db, chapter, created_by_user_id=None)
    tl._publish(db, activity)
    school = tl._make_school(db, "a19s")
    child = tl._make_sectioned_student(db, school, "a19s-one", class_name="5", section="A")
    learning_service.create_assignment(
        db, school=school, learning_activity=activity, assigned_by_user_id=child.user_id,
        class_name="5", student_ids=[child.id], reason="SELF_PRACTICE")
    assert learning_service.set_is_frozen(db, activity.id)
