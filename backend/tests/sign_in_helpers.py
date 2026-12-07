"""Reading wrong-password counts and locks in tests (R3-1, 7 Dec 2026).

Wrong passwords are counted per account AND address (models.SignInFailure),
no longer on users.failed_login_attempts, which now counts wrong two-factor
codes. Tests without a CF-Connecting-IP header all share one address
(rate_limit.UNIDENTIFIED_CLIENT_KEY), so for them this is "the" count.
"""

from datetime import UTC, datetime

from app.models import SignInFailure, User


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def password_count(db, user: User) -> int:
    db.expire_all()
    return sum(row.failed_count for row in db.query(SignInFailure).filter(SignInFailure.user_id == user.id))


def lock_ends(db, user: User) -> datetime | None:
    """When the longest running lock on the account ends, its own or an
    address's; None when nothing is locked."""
    db.expire_all()
    now = datetime.now(UTC)
    stored = db.get(User, user.id)
    ends = [_aware(stored.locked_until)] if stored.locked_until and _aware(stored.locked_until) > now else []
    ends += [
        _aware(row.locked_until)
        for row in db.query(SignInFailure).filter(SignInFailure.user_id == user.id)
        if row.locked_until and _aware(row.locked_until) > now
    ]
    return max(ends, default=None)
