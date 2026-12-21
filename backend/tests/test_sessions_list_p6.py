"""#10 (Phase 6 rehearsal, 21 Dec 2026): Signed-In Devices listed sign-ins
that had already ended -- the ABC Admin's list showed 17 sessions from 2 to
31 days before, past the 12-hour cap, and "Sign out of all 19 devices"
counted them.

The list now keeps a row exactly when get_current_user would still accept a
token for it (session_service.session_is_live). Every test below checks both
sides with real signed tokens: /auth/me answers 200 exactly for the sessions
/auth/sessions lists.
"""
from datetime import datetime, timedelta, timezone

import jwt

from app.core.config import ALGORITHM, SECRET_KEY
from app.core.security import create_access_token, decode_token
from app.models import UserSession
from tests.test_roster import PASSWORD, _login, _make_school_admin, _make_super_admin


def NOW() -> datetime:
    return datetime.now(timezone.utc)


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _row(db, user, *, created_ago: timedelta, seen_ago: timedelta | None = None) -> UserSession:
    """A sign-in made earlier, as production holds them: never revoked."""
    now = NOW()
    row = UserSession(
        user_id=user.id,
        created_at=now - created_ago,
        last_seen_at=now - (seen_ago if seen_ago is not None else timedelta(minutes=1)),
        user_agent="Test Device",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _token(user, session_id: str, issued_ago: timedelta | None = None) -> str:
    """A token for that sign-in, signed by this server. With issued_ago, its
    iat is moved back, as a token from that earlier sign-in carries."""
    token = create_access_token(user.id, user.role, session_id=session_id, password_hash=user.password_hash)
    if issued_ago is None:
        return token
    payload = decode_token(token)
    payload["iat"] = int((NOW() - issued_ago).timestamp())
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def _listed(client, viewer_token: str) -> set[str]:
    response = client.get("/api/auth/sessions", headers=_bearer(viewer_token))
    assert response.status_code == 200
    return {s["id"] for s in response.json()["sessions"]}


def _accepted(client, token: str) -> bool:
    status = client.get("/api/auth/me", headers=_bearer(token)).status_code
    assert status in (200, 401)
    return status == 200


def _assert_list_matches_requests(client, viewer_token: str, tokens: dict[str, str]) -> set[str]:
    listed = _listed(client, viewer_token)
    for session_id, token in tokens.items():
        assert (session_id in listed) == _accepted(client, token), session_id
    return listed


def test_admin_sessions_past_the_twelve_hour_cap_are_not_listed_or_counted(client, db_session):
    admin = _make_super_admin(db_session, "p6-sessions-cap@example.com")
    days_old = _row(db_session, admin, created_ago=timedelta(days=31), seen_ago=timedelta(days=31))
    past_cap = _row(db_session, admin, created_ago=timedelta(hours=13))
    within_cap = _row(db_session, admin, created_ago=timedelta(hours=11))
    viewer = _row(db_session, admin, created_ago=timedelta(minutes=5))
    tokens = {r.id: _token(admin, r.id) for r in (days_old, past_cap, within_cap, viewer)}

    listed = _assert_list_matches_requests(client, tokens[viewer.id], tokens)
    assert listed == {within_cap.id, viewer.id}

    # Signing out a device that already ended: there is nothing to sign out.
    response = client.delete(f"/api/auth/sessions/{past_cap.id}", headers=_bearer(tokens[viewer.id]))
    assert response.status_code == 404
    assert response.json()["detail"]["message"] == "That device is no longer signed in."


def test_school_admin_list_after_a_real_sign_in_counts_only_live_devices(client, db_session):
    admin, _school = _make_school_admin(db_session, "p6-sessions-school@example.com", "P6 Sessions School")
    for days in (2, 9, 31):
        _row(db_session, admin, created_ago=timedelta(days=days), seen_ago=timedelta(days=days))
    headers = _login(client, admin.email)

    sessions = client.get("/api/auth/sessions", headers={**headers, "X-Auth-Role": "ADMIN"}).json()["sessions"]
    assert len(sessions) == 1
    assert sessions[0]["isCurrent"] is True


def test_teacher_sessions_idle_past_two_hours_are_not_listed(client, db_session):
    teacher, _school = _make_school_admin(db_session, "p6-sessions-teacher@example.com", "P6 Teacher School")
    teacher.role = "TEACHER"
    teacher.totp_enabled = False
    db_session.commit()
    idle = _row(db_session, teacher, created_ago=timedelta(hours=4), seen_ago=timedelta(hours=3))
    recent = _row(db_session, teacher, created_ago=timedelta(hours=4), seen_ago=timedelta(hours=1))
    viewer = _row(db_session, teacher, created_ago=timedelta(minutes=5))
    tokens = {r.id: _token(teacher, r.id) for r in (idle, recent, viewer)}

    listed = _assert_list_matches_requests(client, tokens[viewer.id], tokens)
    assert listed == {recent.id, viewer.id}


def test_sessions_from_before_all_sessions_were_ended_are_not_listed(client, db_session):
    """Production rows from before this fix: a deactivation ended every
    session by the timestamp alone and left the rows open. A sign-in after
    it is listed."""
    admin = _make_super_admin(db_session, "p6-sessions-invalidated@example.com")
    before = _row(db_session, admin, created_ago=timedelta(hours=2))
    after = _row(db_session, admin, created_ago=timedelta(minutes=10))
    admin.session_invalidated_at = NOW() - timedelta(hours=1)
    db_session.commit()
    tokens = {
        before.id: _token(admin, before.id, issued_ago=timedelta(hours=2)),
        after.id: _token(admin, after.id),
    }

    listed = _assert_list_matches_requests(client, tokens[after.id], tokens)
    assert listed == {after.id}


def test_password_change_that_keeps_this_browser_signed_in_keeps_it_listed(client, db_session):
    """The session that changed its password began before the change; it is
    still the one in use, so it stays on the list (no password_changed_at
    rule). The other device ends with the change."""
    admin, _school = _make_school_admin(db_session, "p6-sessions-password@example.com", "P6 Password School")
    other = _row(db_session, admin, created_ago=timedelta(minutes=30))
    other_token = _token(admin, other.id)
    headers = {**_login(client, admin.email), "X-Auth-Role": "ADMIN"}

    changed = client.post(
        "/api/auth/change-password",
        json={"currentPassword": PASSWORD, "newPassword": "Rv9#mTq2Lw", "keepSignedIn": True},
        headers=headers,
    )
    assert changed.status_code == 200, changed.json()

    sessions = client.get("/api/auth/sessions", headers=headers).json()["sessions"]
    assert [s["isCurrent"] for s in sessions] == [True]
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    assert not _accepted(client, other_token)


def test_deactivation_ends_the_rows_so_reactivation_brings_none_back(client, db_session):
    admin, _school = _make_school_admin(db_session, "p6-sessions-deact-admin@example.com", "P6 Deactivate School")
    headers = _login(client, admin.email)
    created = client.post(
        "/api/roster/people",
        json={"role": "TEACHER", "fullName": "Reactivated Teacher", "email": "p6-reactivated@example.com"},
        headers=headers,
    )
    teacher_id = created.json()["id"]
    from app.models import User

    teacher = db_session.get(User, teacher_id)
    old = _row(db_session, teacher, created_ago=timedelta(minutes=20))
    old_token = _token(teacher, old.id)
    assert _accepted(client, old_token)

    for active in (False, True):
        response = client.patch(f"/api/roster/people/{teacher_id}/status", json={"isActive": active}, headers=headers)
        assert response.status_code == 200

    db_session.refresh(old)
    assert old.revoked_at is not None
    assert not _accepted(client, old_token)

    # Moved back two seconds so the new token's whole-second iat is clearly
    # after it (a sign-in in the same second as the deactivation is refused).
    db_session.refresh(teacher)
    teacher.session_invalidated_at = teacher.session_invalidated_at - timedelta(seconds=2)
    teacher.must_change_password = False  # as after their first sign-in
    db_session.commit()
    fresh = _row(db_session, teacher, created_ago=timedelta(seconds=0))
    tokens = {old.id: old_token, fresh.id: _token(teacher, fresh.id)}
    assert _assert_list_matches_requests(client, tokens[fresh.id], tokens) == {fresh.id}
