"""Phase 3, Batch B (3 Dec 2026): A-020, A-026, A-031, NEW-A007-1.

A-020 -- the caller's address. Only CF-Connecting-IP, which Render's front
  door (Cloudflare) writes and a caller cannot choose, is trusted, on every
  host. X-Forwarded-For is never read, and in production neither is the
  connection address (the server rewrites it from X-Forwarded-For). With no
  trusted address, every such request shares one rate-limit bucket, and the
  session and audit rows record no address rather than a made-up one.

A-026 -- the operator-key school endpoint (POST /api/platform/schools) is
  gone: a school and its first admin are added by the Super Admin.

A-031 -- which pages may make credentialed requests, pinned (D18: tests
  only, no change in behaviour).

NEW-A007-1 -- a teacher's session ends after 2 hours with nothing done in it
  and within 12 hours, each with a teacher's sentence (D19). Admins are
  unchanged; students keep their 30 minutes (test_student_idle_a007.py).

The mock-paper and teacher-page halves of NEW-A007-1/-2 are frontend:
tests/unit/teacherSessionHold.test.mjs and tests/unit/sitPaperSession.test.mjs.
"""
from datetime import datetime, timedelta, timezone

import pytest
from starlette.requests import Request

import app.dependencies as deps
from app.core import rate_limit as rate_limit_module
from app.models import AuditLog, UserSession
from tests.conftest import TestingSessionLocal
from tests.test_learning import PASSWORD, _login, _make_school, _make_school_admin, _make_teacher

UNIDENTIFIED = "address:unidentified"


def _request(headers: dict, client_host: str = "10.0.0.9") -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/x",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (client_host, 1234),
        "query_string": b"",
    }
    return Request(scope)


@pytest.fixture()
def production(monkeypatch):
    monkeypatch.setattr(rate_limit_module, "IS_PRODUCTION", True, raising=False)


@pytest.fixture(autouse=True)
def _fresh_touch_cache(monkeypatch):
    deps.active_sessions_cache.clear()
    monkeypatch.setattr(deps, "SessionLocal", TestingSessionLocal)
    yield
    deps.active_sessions_cache.clear()


# ---------------------------------------------------------------- A-020


def test_a020_in_production_a_made_up_address_never_chooses_the_bucket(production):
    # On Render the connection address is itself rewritten from
    # X-Forwarded-For, so it is made up here too.
    first = _request({"host": "api.krama.example", "x-forwarded-for": "9.9.9.1"}, client_host="9.9.9.1")
    second = _request({"host": "api.krama.example", "x-forwarded-for": "9.9.9.2"}, client_host="9.9.9.2")
    assert rate_limit_module.get_real_client_ip(first) == UNIDENTIFIED
    assert rate_limit_module.get_real_client_ip(second) == UNIDENTIFIED
    assert rate_limit_module.trusted_client_address(first) is None


def test_a020_the_front_door_address_is_used_on_every_host(production):
    for host in ("api.krama.example", "school-enrichment-backend.onrender.com", "anything.example"):
        request = _request({"host": host, "cf-connecting-ip": "203.0.113.70", "x-forwarded-for": "9.9.9.9"})
        assert rate_limit_module.get_real_client_ip(request) == "203.0.113.70", host


def test_a020_sign_in_is_limited_however_often_the_made_up_address_changes(client, production):
    statuses = []
    for n in range(125):
        client.cookies.clear()
        response = client.post(
            "/api/auth/login",
            json={"identifier": "nobody-a020@example.com", "password": "wrong"},
            headers={"x-forwarded-for": f"198.51.{n // 250}.{n % 250 + 1}"},
        )
        statuses.append(response.status_code)
    assert 429 in statuses


def test_a020_no_made_up_address_is_recorded_on_the_session_or_the_audit_row(client, db_session, production):
    school = _make_school(db_session, "A020REC")
    teacher = _make_teacher(db_session, school, "A020REC")
    response = client.post(
        "/api/auth/login",
        json={"identifier": teacher.user.email, "password": PASSWORD},
        headers={"x-forwarded-for": "6.6.6.6"},
    )
    assert response.status_code == 200, response.text
    db_session.expire_all()
    session = db_session.query(UserSession).filter(UserSession.user_id == teacher.user.id).one()
    assert session.ip_address is None
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.user_id == teacher.user.id, AuditLog.event_type == "auth.login.success")
        .one()
    )
    assert row.ip_address is None


# ---------------------------------------------------------------- A-026


@pytest.mark.parametrize("headers", [{}, {"X-Platform-Key": "test-platform-operator-key"}, {"X-Platform-Key": "x"}])
def test_a026_the_operator_school_endpoint_is_gone(client, headers):
    payload = {
        "schoolName": "Removed Endpoint School",
        "board": "CBSE",
        "adminFullName": "Nobody",
        "adminEmail": "a026@example.com",
        "adminPassword": "Xk4$nQ8vPz",
    }
    response = client.post("/api/platform/schools", json=payload, headers=headers)
    assert response.status_code == 404


def test_a026_no_operator_key_setting_remains():
    from app.core import config

    assert not hasattr(config, "PLATFORM_OPERATOR_KEY")
    assert not any(getattr(route, "path", "").startswith("/api/platform") for route in __import__("app.main").main.app.routes)


# ---------------------------------------------------------------- A-031


def test_a031_the_origin_list_is_exact():
    from app.main import cors_allowed_origins

    production = cors_allowed_origins("https://krama.zetta-metrics.com/", [], True)
    assert production == ["https://krama.zetta-metrics.com"]
    with_extra = cors_allowed_origins(
        "https://krama.zetta-metrics.com", ["https://old.example", "https://krama.zetta-metrics.com"], True
    )
    assert with_extra == ["https://krama.zetta-metrics.com", "https://old.example"]
    assert "http://localhost:3000" not in with_extra
    assert cors_allowed_origins("https://krama.example", [], False) == ["https://krama.example", "http://localhost:3000"]


def test_a031_the_running_app_uses_that_list_and_no_pattern():
    from fastapi.middleware.cors import CORSMiddleware

    from app.core.config import FRONTEND_EXTRA_ORIGINS, FRONTEND_URL, IS_PRODUCTION
    from app.main import app, cors_allowed_origins

    cors = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    assert len(cors) == 1
    options = cors[0].kwargs
    assert options["allow_origins"] == cors_allowed_origins(FRONTEND_URL, FRONTEND_EXTRA_ORIGINS, IS_PRODUCTION)
    assert "*" not in options["allow_origins"]
    assert not options.get("allow_origin_regex")
    assert options["allow_credentials"] is True


def test_a031_another_site_is_not_allowed_to_read_a_signed_in_answer(client, db_session):
    school = _make_school(db_session, "A031R")
    teacher = _make_teacher(db_session, school, "A031R")
    _login(client, teacher.user.email)
    response = client.get(
        "/api/auth/me", headers={"x-auth-role": "TEACHER", "origin": "https://elsewhere.example"}
    )
    assert response.headers.get("access-control-allow-origin") is None


def test_a031_a_change_sent_from_another_site_without_the_token_is_refused(client, db_session):
    school = _make_school(db_session, "A031C")
    teacher = _make_teacher(db_session, school, "A031C")
    _login(client, teacher.user.email)
    refused = client.post(
        "/api/auth/logout", headers={"x-auth-role": "TEACHER", "origin": "https://elsewhere.example"}
    )
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "CSRF_VALIDATION_FAILED"
    assert client.get("/api/auth/me", headers={"x-auth-role": "TEACHER"}).status_code == 200


# ---------------------------------------------------------------- NEW-A007-1


def _teacher_headers(client, db, suffix):
    school = _make_school(db, suffix)
    teacher = _make_teacher(db, school, suffix)
    headers = {**_login(client, teacher.user.email), "x-auth-role": "TEACHER"}
    return teacher.user, headers


def _session_row(db, user_id) -> UserSession:
    db.expire_all()
    rows = db.query(UserSession).filter(UserSession.user_id == user_id).all()
    assert len(rows) == 1
    return rows[0]


def _age(db, user_id, *, idle_minutes: float | None = None, created_minutes_ago: float | None = None):
    row = _session_row(db, user_id)
    now = datetime.now(timezone.utc)
    if idle_minutes is not None:
        row.last_seen_at = now - timedelta(minutes=idle_minutes)
    if created_minutes_ago is not None:
        row.created_at = now - timedelta(minutes=created_minutes_ago)
    db.commit()
    deps.active_sessions_cache.clear()


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


TEACHER_IDLE = (
    "You were signed out after 2 hours with no activity, so the next person on this "
    "computer can't open your classes' work. Sign in again to carry on."
)
TEACHER_CAP = "Your session has reached its 12-hour limit. Sign in again to carry on."


def test_a007_1_the_limits():
    from app.services import session_service

    assert session_service.TEACHER_IDLE_MINUTES == 120
    assert session_service.MAX_SESSION_LIFETIME_MINUTES_BY_ROLE["TEACHER"] == 720
    # The student names other code imports are unchanged.
    assert session_service.STUDENT_IDLE_MINUTES == 30
    assert session_service.STUDENT_IDLE_MESSAGE.startswith("You were signed out after 30 minutes")


def test_a007_1_a_teacher_idle_for_two_hours_is_signed_out_with_the_teacher_sentence(client, db_session):
    user, headers = _teacher_headers(client, db_session, "T7IDLE")
    _age(db_session, user.id, idle_minutes=121)
    response = client.get("/api/auth/me", headers=headers)
    assert response.status_code == 401
    detail = response.json()["detail"]
    assert detail["code"] == "UNAUTHORIZED"
    assert detail["message"] == TEACHER_IDLE


def test_a007_1_a_teacher_inside_two_hours_stays_signed_in(client, db_session):
    user, headers = _teacher_headers(client, db_session, "T7IN")
    _age(db_session, user.id, idle_minutes=118)
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a007_1_a_teacher_session_ends_at_twelve_hours_with_the_teacher_sentence(client, db_session):
    user, headers = _teacher_headers(client, db_session, "T7CAP")
    # In use a moment ago: it is the cap, not the idle limit, that ends it.
    _age(db_session, user.id, idle_minutes=1, created_minutes_ago=12 * 60 + 1)
    response = client.get("/api/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.json()["detail"]["message"] == TEACHER_CAP


def test_a007_1_a_teacher_session_inside_twelve_hours_stays(client, db_session):
    user, headers = _teacher_headers(client, db_session, "T7CAPIN")
    _age(db_session, user.id, idle_minutes=1, created_minutes_ago=11 * 60)
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a007_1_a_signed_out_teacher_session_is_told_it_was_signed_out(client, db_session):
    user, headers = _teacher_headers(client, db_session, "T7REV")
    row = _session_row(db_session, user.id)
    row.revoked_at = datetime.now(timezone.utc)
    row.created_at = datetime.now(timezone.utc) - timedelta(hours=13)
    db_session.commit()
    response = client.get("/api/auth/me", headers=headers)
    assert response.status_code == 401
    # R3-3: a session signed out on purpose says so, not "This session has ended".
    assert response.json()["detail"]["message"] == (
        "You signed out of Krama in another tab, so this page is signed out too. Sign in again to carry on."
    )


def test_a007_1_a_background_request_is_not_a_teachers_activity(client, db_session):
    user, headers = _teacher_headers(client, db_session, "T7BG")
    _age(db_session, user.id, idle_minutes=60)
    before = _aware(_session_row(db_session, user.id).last_seen_at)
    answered = client.get("/api/auth/me", headers={**headers, "x-background-request": "1"})
    assert answered.status_code == 200
    assert _aware(_session_row(db_session, user.id).last_seen_at) == before
    # An ordinary request is.
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    assert _aware(_session_row(db_session, user.id).last_seen_at) > before


def test_a007_1_an_idle_teacher_session_cannot_come_back(client, db_session):
    user, headers = _teacher_headers(client, db_session, "T7BACK")
    _age(db_session, user.id, idle_minutes=125)
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    assert client.get("/api/auth/me", headers=headers).status_code == 401


def test_a007_1_admins_are_unchanged(client, db_session):
    school = _make_school(db_session, "T7ADM")
    admin = _make_school_admin(db_session, school, "T7ADM")
    headers = {**_login(client, admin.email), "x-auth-role": "ADMIN"}
    _age(db_session, admin.id, idle_minutes=5 * 60, created_minutes_ago=5 * 60)
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    _age(db_session, admin.id, created_minutes_ago=12 * 60 + 1)
    ended = client.get("/api/auth/me", headers=headers)
    assert ended.status_code == 401
    # R3-3: the admin is told it was the 12-hour limit.
    assert ended.json()["detail"]["message"] == (
        "Your session has reached its 12-hour limit, so you have been signed out. Sign in again to carry on."
    )


def test_a007_1_the_super_admin_settings_show_the_teacher_limits(client, db_session):
    from tests.test_learning import _make_super_admin

    super_admin = _make_super_admin(db_session, "t7settings")
    headers = {**_login(client, super_admin.email), "x-auth-role": "SUPER_ADMIN"}
    response = client.get("/api/overview/platform", headers=headers)
    assert response.status_code == 200, response.text
    rules = {rule["role"]: rule for rule in response.json()["signIn"]["rules"]}
    assert rules["TEACHER"]["idleMinutes"] == 120
    assert rules["TEACHER"]["idle"] == "2 hours"
    assert rules["TEACHER"]["maxMinutes"] == 720
    assert rules["TEACHER"]["max"] == "12 hours"
    assert rules["STUDENT"]["idleMinutes"] == 30
