"""A Super Admin's own code, for tests of the doors that issue a password
(R4-2, 11 Dec 2026: a Super Admin's session alone never issues one).

Signing in spends the current authenticator step, and a step is taken only
once (A-014), so a test that signs a Super Admin in and then presses Reset
Password in the same 30 seconds would be told the code was just used. This
forgets the last used step first. Tests OF the replay rule don't use it."""
import pyotp

from app.models import User


def own_code(db, user) -> str:
    stored = db.get(User, user.id if isinstance(user, User) else user)
    stored.totp_last_used_step = None
    db.commit()
    return pyotp.TOTP(stored.totp_secret).now()


def signed_in_super_admins_code(client, db) -> str:
    """own_code for the Super Admin signed in on `client`, for helpers that
    hold only the client and its headers."""
    me = client.get("/api/auth/me", headers={"x-auth-role": "SUPER_ADMIN"})
    assert me.status_code == 200, me.text
    return own_code(db, db.query(User).filter(User.email == me.json()["email"]).one())
