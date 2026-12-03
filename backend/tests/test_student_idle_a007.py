"""A-007 (1 Dec 2026): a student's session ends after 30 minutes with
nothing done in it, so the next child on a shared computer cannot open the
first child's dashboard from the browser's history.

Rules under test (session_service.py, STUDENT_IDLE_MINUTES; dependencies.py):
  * idle past the limit -> 401 UNAUTHORIZED with the student sentence;
    inside it -> signed in;
  * teachers are not held to the student's 30 minutes (their own 2 hours
    are tested in test_phase3_batch_b.py, NEW-A007-1); admins are untouched;
  * an idle session cannot come back, and the check writes nothing;
  * a session whose last_seen_at is empty falls back to when it started;
  * a mock paper in progress keeps the session until the paper's deadline;
  * a request the app makes on its own (x-background-request: 1) is answered
    but does not count as activity; an ordinary request does.
"""
from datetime import datetime, timedelta, timezone

import pytest

import app.dependencies as deps
from app.models import UserSession
from app.models.papers import MockPaperSitting
from app.services.session_service import (
    SITTING_EXEMPTION_AFTER_DEADLINE,
    STUDENT_IDLE_MESSAGE,
    STUDENT_IDLE_MINUTES,
)
from tests.conftest import TestingSessionLocal
from tests.test_learning import _login, _make_school, _make_student, _make_teacher
from tests.test_mock_papers import NOW, _world
from tests.test_mock_sittings import SMALL, _paper


@pytest.fixture(autouse=True)
def _fresh_touch_cache(monkeypatch):
    # The touch that moves last_seen_at is debounced per session for two
    # minutes, and runs on its own database session: point it at the test
    # database and start every test with nothing debounced.
    deps.active_sessions_cache.clear()
    monkeypatch.setattr(deps, "SessionLocal", TestingSessionLocal)
    yield
    deps.active_sessions_cache.clear()


def _student_headers(client, db, suffix):
    school = _make_school(db, suffix)
    student = _make_student(db, school, suffix)
    headers = {**_login(client, student.user.email), "x-auth-role": "STUDENT"}
    return student.user, headers


def _only_session(db, user_id) -> UserSession:
    db.expire_all()
    rows = db.query(UserSession).filter(UserSession.user_id == user_id).all()
    assert len(rows) == 1
    return rows[0]


def _set_last_seen(db, user_id, minutes_ago: float | None, *, created_minutes_ago: float | None = None):
    row = _only_session(db, user_id)
    now = datetime.now(timezone.utc)
    row.last_seen_at = None if minutes_ago is None else now - timedelta(minutes=minutes_ago)
    if created_minutes_ago is not None:
        row.created_at = now - timedelta(minutes=created_minutes_ago)
    db.commit()
    deps.active_sessions_cache.clear()
    return row.id


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def test_the_limit_is_thirty_minutes():
    assert STUDENT_IDLE_MINUTES == 30


def test_a_student_idle_past_the_limit_is_signed_out_with_the_student_sentence(client, db_session):
    user, headers = _student_headers(client, db_session, "IDLE1")
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    _set_last_seen(db_session, user.id, STUDENT_IDLE_MINUTES + 1)

    response = client.get("/api/auth/me", headers=headers)
    assert response.status_code == 401, response.text
    detail = response.json()["detail"]
    # UNAUTHORIZED: the code every page already treats as "signed out", so a
    # page holding unsaved work keeps it (frontend lib/errors.ts).
    assert detail["code"] == "UNAUTHORIZED"
    assert detail["message"] == STUDENT_IDLE_MESSAGE
    assert "30 minutes" in detail["message"]


def test_a_student_inside_the_limit_stays_signed_in(client, db_session):
    user, headers = _student_headers(client, db_session, "IDLE2")
    _set_last_seen(db_session, user.id, STUDENT_IDLE_MINUTES - 1)
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a_teacher_is_not_held_to_the_student_limit(client, db_session):
    school = _make_school(db_session, "IDLE3")
    teacher = _make_teacher(db_session, school, "IDLE3")
    headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    _set_last_seen(db_session, teacher.user.id, 60)
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_an_idle_session_cannot_come_back_and_the_check_writes_nothing(client, db_session):
    user, headers = _student_headers(client, db_session, "IDLE4")
    _set_last_seen(db_session, user.id, STUDENT_IDLE_MINUTES + 5)
    before = _only_session(db_session, user.id)
    last_seen, revoked = before.last_seen_at, before.revoked_at

    for _ in range(3):
        assert client.get("/api/auth/me", headers=headers).status_code == 401
        deps.active_sessions_cache.clear()

    after = _only_session(db_session, user.id)
    assert after.last_seen_at == last_seen
    assert after.revoked_at == revoked is None


def test_an_empty_last_seen_falls_back_to_when_the_session_started(client, db_session):
    user, headers = _student_headers(client, db_session, "IDLE5")
    _set_last_seen(db_session, user.id, None, created_minutes_ago=STUDENT_IDLE_MINUTES + 10)
    assert client.get("/api/auth/me", headers=headers).status_code == 401

    other, other_headers = _student_headers(client, db_session, "IDLE6")
    _set_last_seen(db_session, other.id, None, created_minutes_ago=5)
    assert client.get("/api/auth/me", headers=other_headers).status_code == 200


def test_using_the_session_moves_the_clock(client, db_session):
    user, headers = _student_headers(client, db_session, "IDLE7")
    _set_last_seen(db_session, user.id, STUDENT_IDLE_MINUTES - 5)
    started = datetime.now(timezone.utc)

    assert client.get("/api/auth/me", headers=headers).status_code == 200
    moved = _only_session(db_session, user.id).last_seen_at
    assert _aware(moved) >= started - timedelta(seconds=1)


def test_a_background_request_is_answered_but_is_not_activity(client, db_session):
    user, headers = _student_headers(client, db_session, "IDLE8")
    _set_last_seen(db_session, user.id, STUDENT_IDLE_MINUTES - 5)
    before = _only_session(db_session, user.id).last_seen_at

    response = client.get("/api/auth/me", headers={**headers, "x-background-request": "1"})
    assert response.status_code == 200
    assert _only_session(db_session, user.id).last_seen_at == before

    # The same request made by the person does move it.
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    assert _only_session(db_session, user.id).last_seen_at != before


def test_a_mock_paper_in_progress_keeps_the_session_until_its_deadline(client, db_session):
    db = db_session
    w = _world(db, "IDLE9", students=1)
    paper, _viewer = _paper(db, w, SMALL)
    paper.opens_at = NOW - timedelta(minutes=5)
    db.commit()
    student = w["students"][0]
    headers = {**_login(client, student.user.email), "x-auth-role": "STUDENT"}
    started = client.post(f"/api/my-papers/{paper.id}/start", headers=headers)
    assert started.status_code == 200, started.text

    # Thinking on paper: the paper began 46 minutes ago and nothing has been
    # sent for 45; it is still running.
    sitting = db.query(MockPaperSitting).filter(MockPaperSitting.paper_id == paper.id).one()
    sitting.started_at = datetime.now(timezone.utc) - timedelta(minutes=46)
    db.commit()
    _set_last_seen(db, student.user.id, 45)
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    _set_last_seen(db, student.user.id, 45)

    # The page hands the paper in at the deadline: that request, seconds
    # after time-up, must not be what signs the child out.
    sitting.deadline_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    db.commit()
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    _set_last_seen(db, student.user.id, 45)

    # Well past the deadline (and the paper never handed in): the exemption
    # has ended.
    sitting.deadline_at = datetime.now(timezone.utc) - SITTING_EXEMPTION_AFTER_DEADLINE - timedelta(minutes=1)
    db.commit()
    response = client.get("/api/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.json()["detail"]["message"] == STUDENT_IDLE_MESSAGE


def test_an_idle_session_elsewhere_does_not_come_back_when_a_mock_starts(client, db_session):
    """The exemption is for the session sitting the paper, not for the
    student: a session that had already gone idle on another computer (its
    token still valid for hours) must stay ended when the same child starts
    a mock somewhere else. Found on 1 Dec 2026, after A-007 went live."""
    db = db_session
    w = _world(db, "IDLE10", students=1)
    paper, _viewer = _paper(db, w, SMALL)
    paper.opens_at = NOW - timedelta(minutes=5)
    db.commit()
    student = w["students"][0]

    # Computer 1: signed in, then left. Computer 2: signed in now.
    _login(client, student.user.email)
    old_token = client.cookies.get("se_student_sess")
    old_session_id = db.query(UserSession).filter(UserSession.user_id == student.user.id).one().id
    headers = {**_login(client, student.user.email), "x-auth-role": "STUDENT"}
    old = {"Authorization": f"Bearer {old_token}"}

    db.expire_all()
    row = db.get(UserSession, old_session_id)
    row.last_seen_at = datetime.now(timezone.utc) - timedelta(hours=3)
    db.commit()
    deps.active_sessions_cache.clear()
    assert client.get("/api/auth/me", headers=old).status_code == 401

    # The child starts a mock on computer 2.
    assert client.post(f"/api/my-papers/{paper.id}/start", headers=headers).status_code == 200
    deps.active_sessions_cache.clear()

    # Computer 1's session stays ended, and its clock did not move.
    response = client.get("/api/auth/me", headers=old)
    assert response.status_code == 401
    assert response.json()["detail"]["message"] == STUDENT_IDLE_MESSAGE
    db.expire_all()
    assert _aware(db.get(UserSession, old_session_id).last_seen_at) < datetime.now(timezone.utc) - timedelta(hours=2)

    # Computer 2, sitting the paper, is unaffected.
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_the_mock_exemption_covers_a_session_in_use_up_to_the_limit_before_the_paper_began(client, db_session):
    """Pins the margin in session_has_live_sitting: a session last seen a
    couple of minutes before the paper started (Start pressed inside the
    two-minute debounce) is the one sitting it; a session last seen more
    than the idle limit before the paper started had already gone idle
    when it began, and is not covered."""
    db = db_session
    w = _world(db, "IDLE11", students=1)
    paper, _viewer = _paper(db, w, SMALL)
    paper.opens_at = NOW - timedelta(minutes=5)
    db.commit()
    student = w["students"][0]
    headers = {**_login(client, student.user.email), "x-auth-role": "STUDENT"}
    assert client.post(f"/api/my-papers/{paper.id}/start", headers=headers).status_code == 200

    sitting = db.query(MockPaperSitting).filter(MockPaperSitting.paper_id == paper.id).one()
    began = datetime.now(timezone.utc) - timedelta(minutes=45)
    sitting.started_at = began
    db.commit()

    # Last seen 2 minutes before the paper began: covered.
    _set_last_seen(db, student.user.id, (datetime.now(timezone.utc) - (began - timedelta(minutes=2))).total_seconds() / 60)
    assert client.get("/api/auth/me", headers=headers).status_code == 200

    # Last seen 31 minutes before the paper began: not covered.
    _set_last_seen(
        db,
        student.user.id,
        (datetime.now(timezone.utc) - (began - timedelta(minutes=STUDENT_IDLE_MINUTES + 1))).total_seconds() / 60,
    )
    response = client.get("/api/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.json()["detail"]["message"] == STUDENT_IDLE_MESSAGE
