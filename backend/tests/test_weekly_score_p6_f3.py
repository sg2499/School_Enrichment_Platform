"""Phase 6 rehearsal, issue 6 (21 Dec 2026): the weekly report's Practice
Score summed every attempt handed in that week, so Ananya's two blank tries
pulled her score to 6% (12 of 200) while the table showed 8/60 and 4/20.

The score now counts one attempt per set, the one the table counts
(weekly_report_service._counted_attempt: the best by share of marks), among
the attempts handed in that week. A set whose counted attempt still waits
for a teacher's marks joins the score when it is marked.
"""
from datetime import timedelta

from app.core import percentages
from app.models import Attempt, AssignmentTarget, ClassLevel, Evaluation
from app.services import learning_service, weekly_report_pdf
from app.services import weekly_report_service as service
from tests import test_learning
from tests.test_class_analytics import _world

test_learning._CHAPTER_NUM.update({"WSA": 181, "WSB": 182, "WSC": 183, "WSD": 184})


def _target(db, w, student):
    return db.query(AssignmentTarget).filter_by(assignment_id=w["assignment"].id, student_id=student.id).one()


def _hand_in(db, student, target, answers: dict):
    attempt = learning_service.start_attempt(db, student, target.id)
    for question_id, text in answers.items():
        learning_service.save_answer(db, student, attempt.id, question_id, text)
    learning_service.submit_attempt(db, student, attempt.id)
    return db.get(Attempt, attempt.id)


def _auto_right(w) -> dict:
    """Every automatically marked question answered right; the written one blank."""
    return {q.id: q.correct_answer for q in w["qs"][:4]}


def test_blank_tries_no_longer_pull_the_practice_score_down(db_session):
    db = db_session
    w = _world(db, "WSA")
    student = w["students"][0]
    target = _target(db, w, student)
    target.assignment.max_attempts = 3
    db.commit()
    _hand_in(db, student, target, {})
    _hand_in(db, student, target, {})
    best = _hand_in(db, student, target, _auto_right(w))
    evaluation = db.query(Evaluation).filter_by(attempt_id=best.id).one()
    assert 0 < evaluation.final_score < evaluation.max_score  # the blank written answer scored 0

    week = service.monday_of(best.submitted_at.date())
    numbers = service._week_numbers(db, [student.id], week)[student.id]

    assert numbers["percent"] == percentages.whole_percent(evaluation.final_score, evaluation.max_score)
    # Questions Answered still counts what was answered across the week.
    assert numbers["answered"] == 4


def test_the_counted_attempt_is_ranked_on_its_evaluation_not_its_marked_answers():
    """A part-marked attempt (3 of its 3 marked answers right, its written
    answers still waiting: 3/60 so far) must not beat a fully marked 30/60,
    as it would if ranked on the marked answers alone."""
    when = service.week_window(service.monday_of(service.today()))[0]
    part_marked = ("SUBMITTED", when, 3, 60, "PENDING_REVIEW")
    fully_marked = ("EVALUATED", when - timedelta(hours=1), 30, 60, "FINALISED")
    assert service._counted_attempt([part_marked, fully_marked]) == fully_marked
    # A tie on the share goes to the later attempt.
    earlier = ("EVALUATED", when - timedelta(hours=2), 30, 60, "AUTO_FINALISED")
    assert service._counted_attempt([earlier, fully_marked]) == fully_marked


def test_a_set_waiting_for_its_teacher_joins_the_score_when_it_is_marked(db_session):
    db = db_session
    w = _world(db, "WSB")
    student = w["students"][0]
    target = _target(db, w, student)
    written = w["qs"][4]
    attempt = _hand_in(db, student, target, {**_auto_right(w), written.id: "Because the parts are equal."})
    assert db.query(Evaluation).filter_by(attempt_id=attempt.id).one().review_status == "PENDING_REVIEW"

    week = service.monday_of(attempt.submitted_at.date())
    numbers = service._week_numbers(db, [student.id], week)[student.id]
    assert numbers["percent"] is None
    # Its automatically marked answers are marked already, so the report
    # says the marks are coming rather than that there are none.
    assert numbers["marked"] > 0 and numbers["marksToCome"] is True

    # Through the whole report and its PDF, as a parent receives it.
    class_level = db.query(ClassLevel).filter(ClassLevel.code == "5").first()
    page = service.build(db, school=w["school"], class_level=class_level, section="A", week_start=week, students=[student])[0]
    assert page["weekNumbers"]["percent"] is None and page["weekNumbers"]["marksToCome"] is True
    row = next(r for r in page["sets"] if r["attempts"])
    assert row["marksToCome"] is True  # the table says the same
    tile = next(t for t in weekly_report_pdf._glance(page)[0].tiles if t["label"] == "Practice Score")
    assert tile["value"] == "—" and tile["note"] == "Waiting for the teacher's marks"
    assert weekly_report_pdf.render([page]).startswith(b"%PDF")


def test_a_week_with_nothing_handed_in_still_says_no_marked_answers_yet():
    page = {
        "totals": {"given": 0, "done": 0, "onTime": 0, "late": 0, "notDone": 0, "open": 0},
        "weekNumbers": {"answered": 0, "marked": 0, "percent": None, "ownPractice": 0},
    }
    tile = next(t for t in weekly_report_pdf._glance(page)[0].tiles if t["label"] == "Practice Score")
    assert tile["note"] == "No marked answers yet"


def test_only_the_attempts_handed_in_that_week_count(db_session):
    """Pinned, as it is the one place the tile and the table can still
    differ: the table's row counts the set's best attempt whenever it was
    handed in; the tile counts the best among the week's own attempts. The
    report says so (the next test)."""
    db = db_session
    w = _world(db, "WSC")
    student = w["students"][0]
    target = _target(db, w, student)
    good = _hand_in(db, student, target, _auto_right(w))
    good.submitted_at = good.submitted_at - timedelta(days=7)
    db.commit()
    blank = _hand_in(db, student, target, {})

    this_week = service.monday_of(blank.submitted_at.date())
    assert service._week_numbers(db, [student.id], this_week)[student.id]["percent"] == 0
    last_week = service.monday_of(good.submitted_at.date())
    evaluation = db.query(Evaluation).filter_by(attempt_id=good.id).one()
    assert service._week_numbers(db, [student.id], last_week)[student.id]["percent"] == percentages.whole_percent(
        evaluation.final_score, evaluation.max_score
    )


def test_a_report_whose_score_and_table_differ_says_why(db_session):
    """R6-2 (22 Dec 2026): a child does badly one week and well the next. The
    first week's report then shows the good marks in its table beside the
    first week's own score."""
    db = db_session
    w = _world(db, "WSD")
    student = w["students"][0]
    target = _target(db, w, student)
    blank = _hand_in(db, student, target, {})
    week = service.monday_of(blank.submitted_at.date())
    better = _hand_in(db, student, target, _auto_right(w))
    better.submitted_at = better.submitted_at + timedelta(days=7)
    db.commit()

    class_level = db.query(ClassLevel).filter(ClassLevel.code == "5").first()
    page = service.build(db, school=w["school"], class_level=class_level, section="A", week_start=week, students=[student])[0]
    row = next(r for r in page["sets"] if r["attempts"])
    assert row["score"] > 0 and page["weekNumbers"]["percent"] == 0
    note = weekly_report_pdf.practice_score_note(page)
    assert note == (
        "The Practice Score is from work handed in this week. "
        "The score beside each set is its best result, whenever it was handed in."
    )
    assert note in [getattr(part, "text", None) for part in weekly_report_pdf._glance(page)]
    assert weekly_report_pdf.render([page]).startswith(b"%PDF")

    # Nothing to explain without a score, and no table to speak of without sets.
    assert weekly_report_pdf.practice_score_note({**page, "weekNumbers": {"percent": None}}) is None
    assert weekly_report_pdf.practice_score_note({**page, "sets": []}) == "The Practice Score is from work handed in this week."
