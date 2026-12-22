"""R6-1 (Phase 6 re-audit, 22 Dec 2026): a page is answered only as the
person it was opened for.

One browser holds one session per role. When a second teacher (or admin, or
student) signs in on it, their cookie takes the first one's place, and a
page the first person left open used to carry on under the second person's
name: a report-card setting typed by one admin was saved, and logged, as the
other's. The page now names the person it was opened for (X-Page-User,
frontend/lib/pagePerson.ts) and the server refuses when the session it holds
for that role is someone else's.

A refusal must also leave the other person's session exactly as it was: not
renewed, not marked as used, not signed out.
"""
from datetime import datetime, timedelta, timezone

import pytest

from app import dependencies
from app.core.security import create_access_token
from app.models import AuditLog, User, UserSession
from tests import test_learning
from tests.test_learning import (
    _login,
    _make_school,
    _make_school_admin,
    _make_sectioned_student,
    _make_super_admin,
    _make_teacher,
)

test_learning._CHAPTER_NUM["R61"] = 92

SENTENCE = {
    "STUDENT": "Another student has signed in to Krama in this browser since this page was opened. Sign in as yourself to carry on.",
    "TEACHER": "Another teacher has signed in to Krama in this browser since this page was opened. Sign in as yourself to carry on.",
    "ADMIN": "Another school admin has signed in to Krama in this browser since this page was opened. Sign in as yourself to carry on.",
    "SUPER_ADMIN": "Another Super Admin has signed in to Krama in this browser since this page was opened. Sign in as yourself to carry on.",
}
COOKIE = {
    "STUDENT": "se_student_sess",
    "TEACHER": "se_teacher_sess",
    "ADMIN": "se_admin_sess",
    "SUPER_ADMIN": "se_super_admin_sess",
}


def _two_people(db, role: str, suffix: str) -> tuple[User, User]:
    school = _make_school(db, suffix)
    people = []
    for n in ("A", "B"):
        tag = f"{suffix}{n}"
        if role == "TEACHER":
            person = _make_teacher(db, school, tag).user
        elif role == "ADMIN":
            person = _make_school_admin(db, school, tag)
        elif role == "SUPER_ADMIN":
            person = _make_super_admin(db, tag)
        else:
            person = _make_sectioned_student(db, school, tag, class_name="5", section="A").user
        people.append(person)
    db.commit()
    return people[0], people[1]


def _headers(client, role: str, page_user: str | None = None) -> dict:
    headers = {"x-auth-role": role, "x-csrf-token": client.cookies.get("se_csrf") or ""}
    if page_user is not None:
        headers["x-page-user"] = page_user
    return headers


def _said(response):
    detail = response.json()["detail"]
    return response.status_code, detail["code"], detail["message"], (detail.get("details") or {}).get("pageUserChanged")


@pytest.mark.parametrize("role", ["STUDENT", "TEACHER", "ADMIN", "SUPER_ADMIN"])
def test_a_page_opened_by_someone_else_is_refused_in_its_own_words(client, db_session, role):
    first, second = _two_people(db_session, role, f"R61{role[:3]}{'X' if role == 'SUPER_ADMIN' else ''}")
    _login(client, first.email)
    _login(client, second.email)

    refused = client.get("/api/auth/sessions", headers=_headers(client, role, first.id))
    assert _said(refused) == (401, "UNAUTHORIZED", SENTENCE[role], True)
    # The person who is signed in now carries on, on their own pages...
    assert client.get("/api/auth/sessions", headers=_headers(client, role, second.id)).status_code == 200
    # ...and a page that names nobody (one loaded before this shipped, a
    # script) is answered as it always was.
    assert client.get("/api/auth/sessions", headers=_headers(client, role)).status_code == 200


def test_a_change_from_that_page_is_not_made_as_the_other_person(client, db_session):
    db = db_session
    first, second = _two_people(db, "ADMIN", "R61W")
    _login(client, first.email)
    _login(client, second.email)
    refused = client.post("/api/auth/logout-all-sessions", headers=_headers(client, "ADMIN", first.id))
    assert _said(refused)[0] == 401
    db.expire_all()
    assert db.get(User, second.id).session_invalidated_at is None
    assert not db.query(AuditLog).filter(AuditLog.event_type == "auth.logout_all_sessions", AuditLog.user_id == second.id).all()


def test_sign_out_on_that_page_never_signs_the_other_person_out(client, db_session):
    db = db_session
    first, second = _two_people(db, "TEACHER", "R61O")
    _login(client, first.email)
    _login(client, second.email)
    held = client.cookies.get(COOKIE["TEACHER"])

    refused = client.post("/api/auth/logout", headers=_headers(client, "TEACHER", first.id))
    assert refused.status_code == 401
    assert client.cookies.get(COOKIE["TEACHER"]) == held
    db.expire_all()
    rows = db.query(UserSession).filter(UserSession.user_id == second.id).all()
    assert rows and all(row.revoked_at is None for row in rows)
    assert client.get("/api/auth/me", headers=_headers(client, "TEACHER")).status_code == 200


@pytest.mark.parametrize("method", ["get", "post"])
def test_the_refusal_neither_renews_nor_marks_the_other_persons_session(client, db_session, monkeypatch, method):
    """A page left behind asks every so often (a result page does each
    minute). If that counted as the other person using their session, or
    renewed it, a shared computer would never reach its idle limit."""
    db = db_session
    first, second = _two_people(db, "TEACHER", f"R61N{method[0]}")
    _login(client, first.email)
    _login(client, second.email)
    row = (
        db.query(UserSession)
        .filter(UserSession.user_id == second.id, UserSession.revoked_at.is_(None))
        .order_by(UserSession.created_at.desc())
        .first()
    )
    # Any accepted request would now renew the cookie.
    real_minutes = dependencies.expire_minutes_for_role
    monkeypatch.setattr(dependencies, "expire_minutes_for_role", lambda role: real_minutes(role) * 10)
    touched = []
    monkeypatch.setattr(dependencies, "_touch_session_activity", lambda session_id: touched.append(session_id))
    monkeypatch.setattr(dependencies, "_update_user_activity", lambda user_id: touched.append(user_id))
    dependencies.active_sessions_cache.clear()
    dependencies.active_users_cache.clear()

    path = "/api/auth/sessions" if method == "get" else "/api/auth/logout-all-sessions"
    refused = getattr(client, method)(path, headers=_headers(client, "TEACHER", first.id))
    assert refused.status_code == 401
    assert "set-cookie" not in refused.headers
    assert touched == [] and not dependencies.active_sessions_cache and not dependencies.active_users_cache

    # (guard) The same request from the right person's page does both.
    counted = client.get("/api/auth/sessions", headers=_headers(client, "TEACHER", second.id))
    assert counted.status_code == 200 and COOKIE["TEACHER"] in counted.headers.get("set-cookie", "")
    assert row.id in touched


def test_a_session_that_is_over_says_so_whoever_the_page_names(client, db_session):
    """The checks on the session itself come first, so the reason given is
    the true one."""
    db = db_session
    first, second = _two_people(db, "TEACHER", "R61E")
    _login(client, second.email)
    db.query(UserSession).filter(UserSession.user_id == second.id).update(
        {"last_seen_at": datetime.now(timezone.utc) - timedelta(hours=3)}
    )
    db.commit()
    refused = client.get("/api/auth/sessions", headers=_headers(client, "TEACHER", first.id))
    assert refused.status_code == 401
    assert "2 hours" in refused.json()["detail"]["message"]


def test_a_script_with_its_own_token_is_not_asked(client, db_session):
    first, second = _two_people(db_session, "TEACHER", "R61T")
    token = create_access_token(second.id, "TEACHER", password_hash=second.password_hash)
    answered = client.get(
        "/api/auth/me", headers={"authorization": f"Bearer {token}", "x-page-user": first.id}
    )
    assert answered.status_code == 200


def test_a_first_password_page_left_by_someone_else_cannot_choose_the_other_persons_password(client, db_session):
    """The mismatch is said before "Choose a new password": the page belongs
    to someone who has nothing to choose."""
    db = db_session
    first, second = _two_people(db, "STUDENT", "R61P")
    second.must_change_password = True
    db.commit()
    _login(client, first.email)
    _login(client, second.email)
    refused = client.get("/api/auth/sessions", headers=_headers(client, "STUDENT", first.id))
    assert _said(refused)[2] == SENTENCE["STUDENT"]


def test_a_browser_on_kramas_own_address_may_send_the_name(client):
    """In production the pages call the API at another address, so the
    browser asks first which headers it may send. If this one were not
    allowed, every signed-in request would fail."""
    from app.main import _cors_origins

    origin = _cors_origins[0]
    asked = client.options(
        "/api/auth/me",
        headers={
            "origin": origin,
            "access-control-request-method": "GET",
            "access-control-request-headers": "x-auth-role,x-csrf-token,x-page-user",
        },
    )
    assert asked.status_code == 200
    assert asked.headers["access-control-allow-origin"] == origin
    assert "x-page-user" in asked.headers["access-control-allow-headers"].lower()
