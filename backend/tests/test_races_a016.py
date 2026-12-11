"""A-016 on a real database: two requests at once must not give a child a
500 for pressing a button twice.

These run only against Postgres (TEST_DATABASE_URL), because SQLite
serialises writes and ignores row locks, so the race cannot happen there --
which is precisely why the suite never saw it (A-027). They skip otherwise,
so an ordinary run is unchanged.
"""
import os
import threading
import time

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text

from app.database import Base
from app.models import AssignmentTarget, Attempt, AttemptAnswer, Evaluation, Student
from app.services import learning_service
from tests import test_learning
from tests.test_class_analytics import _world

test_learning._CHAPTER_NUM.update({"RACEA": 181, "RACEB": 182, "RACEC": 183, "RACED": 184, "RACEE": 185, "RACEF": 186})

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="a race needs a real database; SQLite serialises writes and ignores row locks",
)


def _both(session_factory, fn):
    """Run fn in two sessions that start at the same moment."""
    results, barrier = [None, None], threading.Barrier(2)

    def run(i):
        db = session_factory()
        try:
            barrier.wait()
            results[i] = ("ok", fn(db))
        except Exception as e:  # noqa: BLE001 -- the whole point is what it is
            results[i] = ("error", f"{type(e).__name__}: {e}")
        finally:
            db.close()

    threads = [threading.Thread(target=run, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


@pytest.fixture()
def sessions(db_session):
    from tests.conftest import TestingSessionLocal

    Base.metadata.create_all(bind=db_session.get_bind())
    return TestingSessionLocal


def test_two_starts_at_once_give_one_attempt_and_no_error(db_session, sessions):
    w = _world(db_session, "RACEA")
    student = w["students"][0]
    target = w["targets"][0] if "targets" in w else None
    if target is None:
        from app.models import AssignmentTarget

        target = (
            db_session.query(AssignmentTarget)
            .filter_by(assignment_id=w["assignment"].id, student_id=student.id)
            .one()
        )
    db_session.commit()

    results = _both(sessions, lambda db: learning_service.start_attempt(db, db.get(type(student), student.id), target.id).id)

    assert [r[0] for r in results] == ["ok", "ok"], results
    assert results[0][1] == results[1][1], "both requests must land on the same attempt"
    assert db_session.query(Attempt).filter_by(assignment_target_id=target.id).count() == 1


def test_two_saves_of_one_question_keep_this_requests_answer(db_session, sessions):
    """The conflict branch in save_answer. Returning the winner's row would
    drop what this child just typed while the screen said saved, so the
    loser applies its own answer to the row the winner made."""
    from app.models import AssignmentTarget

    w = _world(db_session, "RACEB")
    student = w["students"][0]
    target = (
        db_session.query(AssignmentTarget)
        .filter_by(assignment_id=w["assignment"].id, student_id=student.id)
        .one()
    )
    attempt = learning_service.start_attempt(db_session, student, target.id)
    question_id = w["qs"][0].id
    db_session.commit()

    texts = iter(["first text", "second text"])
    results = _both(
        sessions,
        lambda db: learning_service.save_answer(
            db, db.get(type(student), student.id), attempt.id, question_id, next(texts)
        ).id,
    )

    assert [r[0] for r in results] == ["ok", "ok"], results
    db_session.expire_all()
    rows = (
        db_session.query(AttemptAnswer)
        .filter_by(attempt_id=attempt.id, question_id=question_id)
        .all()
    )
    assert len(rows) == 1, "the unique constraint must still hold"
    assert rows[0].response_text in {"first text", "second text"}


def test_two_submits_at_once_make_one_evaluation(db_session, sessions):
    """The lock in submit_attempt. Both requests must come back with the
    same evaluation, and there must be exactly one."""
    from app.models import AssignmentTarget

    w = _world(db_session, "RACEC")
    student = w["students"][1]
    target = (
        db_session.query(AssignmentTarget)
        .filter_by(assignment_id=w["assignment"].id, student_id=student.id)
        .one()
    )
    attempt = learning_service.start_attempt(db_session, student, target.id)
    learning_service.save_answer(db_session, student, attempt.id, w["qs"][0].id, "1")
    db_session.commit()

    results = _both(
        sessions,
        lambda db: learning_service.submit_attempt(db, db.get(type(student), student.id), attempt.id).id,
    )

    assert [r[0] for r in results] == ["ok", "ok"], results
    assert results[0][1] == results[1][1], "both requests must land on the same evaluation"
    assert db_session.query(Evaluation).filter_by(attempt_id=attempt.id).count() == 1


# --- R4-1 (Phase 4 re-audit, 10 Dec 2026): a start that lands in the gap ----
#
# The test above starts both requests at the same moment, so both usually
# read before either commits, and the unique constraint sorts it out. R4-1 is
# the other order: request A commits AFTER request B has looked for an open
# attempt and BEFORE B counts the attempts. B then saw "none open" and "one
# attempt, still open", and told the child "Submit your current attempt
# before starting a new one." -- or, on a one-attempt set, that every attempt
# was used. Nothing was lost, but a child was told something untrue.
#
# These tests put A in exactly that gap, every time. A hook on B's own
# connection starts A just before B's count query runs, then waits until A
# has either finished (the old code: no lock, so A commits in the gap) or is
# waiting on a row lock (the fixed code: B holds the practice row, so A
# waits, and then finds B's attempt and resumes it).


def _outcome(fn):
    try:
        return ("ok", fn())
    except HTTPException as e:
        return ("refused", e.status_code, (e.detail or {}).get("code"), (e.detail or {}).get("message"))
    except Exception as e:  # noqa: BLE001 -- the whole point is what it is
        return ("error", f"{type(e).__name__}: {e}")


def _wait_until_done_or_waiting_on_a_lock(session_factory, thread, pid_box, timeout=10.0):
    """True once the thread has finished or its connection is waiting on a
    lock. Read from a third connection; pg_stat_activity is read afresh each
    time (a transaction keeps one snapshot of it, so roll back between)."""
    watcher = session_factory()
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not thread.is_alive():
                return True
            pid = pid_box.get("pid")
            if pid is not None:
                wait = watcher.execute(
                    text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid}
                ).scalar()
                watcher.rollback()
                if wait == "Lock":
                    return True
            time.sleep(0.02)
        return False
    finally:
        watcher.close()


def _start_with_another_in_the_gap(session_factory, student_id, target_id):
    """Run request B; request A runs in the gap before B counts attempts.
    Returns (B's outcome, A's outcome, whether A was seen to settle)."""
    a_out, a_pid, state = {}, {}, {"fired": False, "settled": None, "thread": None}

    def run_a():
        db = session_factory()
        try:
            a_pid["pid"] = db.execute(text("SELECT pg_backend_pid()")).scalar()
            a_out["r"] = _outcome(
                lambda: learning_service.start_attempt(db, db.get(Student, student_id), target_id).id
            )
        finally:
            db.close()

    db_b = session_factory()
    conn_b = db_b.connection()

    def before_count(conn, cursor, statement, parameters, context, executemany):
        # Once only, and only on B's connection (A runs the same query).
        if state["fired"] or "count(attempts.id)" not in statement.lower():
            return
        state["fired"] = True
        state["thread"] = threading.Thread(target=run_a)
        state["thread"].start()
        state["settled"] = _wait_until_done_or_waiting_on_a_lock(session_factory, state["thread"], a_pid)

    event.listen(conn_b, "before_cursor_execute", before_count)
    try:
        b_out = _outcome(lambda: learning_service.start_attempt(db_b, db_b.get(Student, student_id), target_id).id)
    finally:
        event.remove(conn_b, "before_cursor_execute", before_count)
        db_b.close()
        if state["thread"] is not None:
            state["thread"].join(timeout=15)
    return b_out, a_out.get("r"), state["settled"], state["fired"]


def _target_of(db, w, student):
    return (
        db.query(AssignmentTarget)
        .filter_by(assignment_id=w["assignment"].id, student_id=student.id)
        .one()
    )


def test_a_start_landing_in_the_gap_resumes_the_other_attempt(db_session, sessions):
    w = _world(db_session, "RACED")
    student = w["students"][0]
    target = _target_of(db_session, w, student)
    db_session.commit()

    b, a, settled, fired = _start_with_another_in_the_gap(sessions, student.id, target.id)

    assert fired, "the hook must have put the other request in the gap"
    assert settled, "the other request neither finished nor waited on the practice row"
    assert b[0] == "ok", f"this request refused the child: {b}"
    assert a is not None and a[0] == "ok", f"the other request refused the child: {a}"
    assert a[1] == b[1], "both requests must land on the same attempt"
    db_session.expire_all()
    rows = db_session.query(Attempt).filter_by(assignment_target_id=target.id).all()
    assert [(r.attempt_number, r.status) for r in rows] == [(1, "IN_PROGRESS")]


def test_a_start_landing_in_the_gap_on_a_one_attempt_set_is_not_told_all_are_used(db_session, sessions):
    w = _world(db_session, "RACEE")
    w["assignment"].max_attempts = 1
    student = w["students"][0]
    target = _target_of(db_session, w, student)
    db_session.commit()

    b, a, settled, fired = _start_with_another_in_the_gap(sessions, student.id, target.id)

    assert fired and settled
    assert b[0] == "ok", f"this request refused the child: {b}"
    assert a is not None and a[0] == "ok", f"the other request refused the child: {a}"
    assert a[1] == b[1]
    db_session.expire_all()
    assert db_session.query(Attempt).filter_by(assignment_target_id=target.id).count() == 1


def test_a_start_waiting_on_a_practice_that_is_taken_off_says_so(db_session, sessions):
    """The practice row is deleted (a section move, P4-D5) while a start
    waits for it. The child is told it is no longer on their list -- never a
    raw error. A pin: the old code reached the same sentence another way."""
    w = _world(db_session, "RACEF")
    student = w["students"][0]
    target = _target_of(db_session, w, student)
    db_session.commit()
    student_id, target_id = student.id, target.id

    remover = sessions()
    remover.query(AssignmentTarget).filter(AssignmentTarget.id == target_id).delete(synchronize_session=False)
    remover.flush()  # row locked by the delete, not committed yet

    out, pid = {}, {}

    def run():
        db = sessions()
        try:
            pid["pid"] = db.execute(text("SELECT pg_backend_pid()")).scalar()
            out["r"] = _outcome(lambda: learning_service.start_attempt(db, db.get(Student, student_id), target_id).id)
        finally:
            db.close()

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert _wait_until_done_or_waiting_on_a_lock(sessions, thread, pid), "the start neither finished nor waited"
        remover.commit()
    finally:
        remover.close()
        thread.join(timeout=15)

    assert out["r"][:3] == ("refused", 404, "NOT_FOUND"), out["r"]
    assert out["r"][3] == "This practice is no longer on your list."
