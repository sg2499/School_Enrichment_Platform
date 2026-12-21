"""Phase 6 rehearsal, issue 5 (21 Dec 2026): a profile photo could be
uploaded and changed but never removed. DELETE /api/auth/profile-photo takes
the signed-in person's own photo away, from every column it is kept in."""
from io import BytesIO

import pytest
from PIL import Image

from app.models import AuditLog, Student, Teacher, User
from tests.test_learning import (
    _login,
    _make_school,
    _make_school_admin,
    _make_student,
    _make_super_admin,
    _make_teacher,
)


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (4, 4), color=(40, 40, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def _person(db, role: str, suffix: str) -> User:
    if role == "SUPER_ADMIN":
        return _make_super_admin(db, suffix)
    school = _make_school(db, suffix)
    if role == "ADMIN":
        return _make_school_admin(db, school, suffix)
    if role == "TEACHER":
        return db.get(User, _make_teacher(db, school, suffix).user_id)
    return db.get(User, _make_student(db, school, suffix).user_id)


def _profile(db, user: User):
    if user.role == "STUDENT":
        return db.query(Student).filter_by(user_id=user.id).one()
    if user.role == "TEACHER":
        return db.query(Teacher).filter_by(user_id=user.id).one()
    return None


def _removals(db, user_id: str) -> int:
    return db.query(AuditLog).filter_by(event_type="auth.profile_photo.removed", user_id=user_id).count()


@pytest.mark.parametrize("role", ["STUDENT", "TEACHER", "ADMIN", "SUPER_ADMIN"])
def test_each_role_removes_their_own_photo_everywhere_it_is_kept(client, db_session, role):
    db = db_session
    user = _person(db, role, f"photo-rm-{role.lower().replace('_', '-')}")
    headers = {**_login(client, user.email), "X-Auth-Role": role}
    uploaded = client.post("/api/auth/profile-photo", files={"file": ("me.png", _png(), "image/png")}, headers=headers)
    assert uploaded.status_code == 200
    # An older photo on the account itself as well: the screen falls back to
    # it when the profile has none, so it must go too.
    db.refresh(user)
    user.photo_url = user.photo_url or "data:image/png;base64,AAAA"
    db.commit()
    assert client.get(f"/api/auth/profile-photo/{user.id}", headers=headers).status_code == 200

    removed = client.delete("/api/auth/profile-photo", headers=headers)

    assert removed.status_code == 200
    body = removed.json()
    assert body["removed"] is True
    assert body["user"]["profilePhotoUrl"] is None
    db.expire_all()
    assert db.get(User, user.id).photo_url is None
    profile = _profile(db, user)
    if profile is not None:
        assert profile.photo_url is None
    assert client.get(f"/api/auth/profile-photo/{user.id}", headers=headers).status_code == 404
    assert client.get("/api/auth/me", headers=headers).json()["profilePhotoUrl"] is None
    assert _removals(db, user.id) == 1
    # The record says that it was removed, never what the photo was.
    row = db.query(AuditLog).filter_by(event_type="auth.profile_photo.removed", user_id=user.id).one()
    assert "base64" not in (row.event_data_json or "")


def test_removing_when_there_is_no_photo_changes_nothing(client, db_session):
    db = db_session
    user = _person(db, "STUDENT", "photo-rm-none")
    headers = _login(client, user.email)

    response = client.delete("/api/auth/profile-photo", headers=headers)

    assert response.status_code == 200
    assert response.json()["removed"] is False
    assert _removals(db, user.id) == 0


def test_removing_needs_a_signed_in_person(client):
    assert client.delete("/api/auth/profile-photo").status_code in (401, 403)
