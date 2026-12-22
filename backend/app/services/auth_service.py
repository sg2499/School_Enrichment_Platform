"""Login, session-payload shaping, and force-logout.

Refactor of MathPath's app/services/auth_service.py (Phase 0 audit) --
mechanics unchanged, user_payload()'s student block swapped from
currentModuleId/currentLevelId (DPS curriculum pointers, no equivalent
here) to schoolId (this platform's multi-tenant anchor).
"""
import math
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import case, func
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, joinedload

from app.core.errors import WAY_IN_FOR_ROLE, api_error, who_can_help, wrong_way_in_message
from app.core.rate_limit import UNIDENTIFIED_CLIENT_KEY, get_real_client_ip
from app.core.security import (
    create_access_token,
    create_two_factor_challenge_token,
    verify_dummy_password,
    verify_sign_in_password,
)
from app.models import School, SchoolAdmin, SignInFailure, Student, Teacher, User
from app.models.models import uuid_str
from app.services.audit_service import log_audit_event
from app.services.session_service import revoke_all_sessions_for_user, start_session

# Per-account login lockout (2026-08-19 security hardening). The existing
# slowapi rate limit on POST /auth/login (5/minute) is per-IP -- it does
# nothing against a credential-stuffing attempt spread across many source
# IPs, or one aimed at a single high-value account from a shared school
# network where blocking the IP would also lock out legitimate users. This
# is a second, independent layer keyed to the account itself.
MAX_FAILED_LOGIN_ATTEMPTS = 5
# R3-1 (7 Dec 2026): wrong passwords lock the ADDRESS they came from out of
# the account (sign_in_failures). The account itself locks for everyone only
# when this many wrong passwords, from all addresses together, arrive within
# WRONG_PASSWORD_WINDOW_MINUTES (NEW-R3S2-1) -- three networks' worth, so
# guessing spread across many networks, not one person (or one prankster) on
# one. An address's own count also starts again after a window with no wrong
# password from it.
ACCOUNT_LOCK_AFTER_WRONG_PASSWORDS = 15
WRONG_PASSWORD_WINDOW_MINUTES = 60
LOCKOUT_DURATION_MINUTES = 15

# How long the lock lasts, by role (A-021, 1 Dec 2026; Shailesh's decision:
# student 2 minutes, teacher 5, admins unchanged at 15). Sign-in codes are
# sequential within a school, so a child who types a classmate's code -- or
# the teacher's -- five times with the wrong password used to lock that
# person out for the first quarter-hour of a lesson. Five attempts stays the
# rule for everyone; only the wait changes. Admins and Super Admins keep 15
# minutes: theirs are the accounts worth the strictest wall, and they are the
# only accounts with two-factor, whose wrong codes lock through the same
# counter (routes_auth.py, two_factor_verify_login).
LOCKOUT_MINUTES_BY_ROLE: dict[str, int] = {
    "STUDENT": 2,
    "TEACHER": 5,
}


def lockout_minutes_for_role(role: str | None) -> int:
    return LOCKOUT_MINUTES_BY_ROLE.get(role or "", LOCKOUT_DURATION_MINUTES)


# Who can open a locked account sooner, said in the lock sentence (A-021;
# R3-3, 4 Dec 2026, added the admins'). The callers' rule is routes_roster's
# _manageable_account and unlock_person; a Super Admin is opened by
# backend/scripts/unlock_account.py (or another Super Admin, through the API).
# An admin and a Super Admin are told the same words: this sentence reaches
# whoever typed the email, signed in or not, and a different one would tell
# a guesser which emails belong to Super Admins.
_UNLOCKED_BY = {
    "STUDENT": "ask your teacher to unlock it now",
    "TEACHER": "ask your school admin to unlock it now",
    "ADMIN": "ask your platform administrator to unlock it now",
    "SUPER_ADMIN": "ask your platform administrator to unlock it now",
}


def _minutes(n: int) -> str:
    return f"{n} minute" if n == 1 else f"{n} minutes"


def lock_minutes_left(user: User) -> int:
    """Whole minutes until this account's lock runs out, rounded up: what a
    later attempt is told (R3-3: it used to say "a few minutes" whatever the
    lock, which for an admin meant up to fifteen)."""
    if not user.locked_until:
        return 0
    seconds = (_aware_utc(user.locked_until) - datetime.now(timezone.utc)).total_seconds()
    return max(1, math.ceil(seconds / 60))


def lockout_message(role: str | None, *, minutes: int, just_locked: bool = True) -> str:
    """What a locked account is told at sign-in, in its own role's words:
    how long, and who can open it sooner (A-021, R3-3). `just_locked` is the
    attempt that began the lock (the full length); a later attempt is told
    the minutes left.

    Naming the role here tells nobody anything new: the sign-in answers 423
    only for an account that exists, and the length of the lock already
    differs by role."""
    how_long = f"for {_minutes(minutes)}" if just_locked else f"for {_minutes(minutes)} more"
    helper = _UNLOCKED_BY.get(role or "", _UNLOCKED_BY["ADMIN"])
    return (
        f"Too many incorrect sign-in attempts. This account is locked {how_long}. "
        f"Try again after that, or {helper}."
    )


def code_lockout_message(role: str | None, *, minutes: int, just_locked: bool = True) -> str:
    """What a signed-in admin is told when wrong two-factor codes on their
    Security page (or, for a Super Admin, in Reset Two-Factor) have locked
    the account (NEW-P3-1, 10 Dec 2026). Those codes count on the same
    counter as wrong codes at sign-in, so the lock is the same lock: it
    stops new sign-ins too, and the sentence says so."""
    helper = _UNLOCKED_BY.get(role or "", _UNLOCKED_BY["ADMIN"])
    if just_locked:
        return (
            f"Too many incorrect codes. This account is locked for {_minutes(minutes)}, for signing in too. "
            f"Try again after that, or {helper}."
        )
    # Already locked when the request came: by wrong codes, or by wrong
    # passwords from many networks (R3-1) -- the lock does not say which, so
    # neither does the sentence.
    return (
        f"This account is locked for {_minutes(minutes)} more after too many incorrect sign-in attempts or codes, "
        f"for signing in too. Try again after that, or {helper}."
    )


def _aware_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _is_locked(user: User) -> bool:
    return bool(user.locked_until) and _aware_utc(user.locked_until) > datetime.now(timezone.utc)


# Public alias -- routes_auth.py's two_factor_verify_login (A9 fix) needs the
# same lockout check login() uses below, so this one is exported rather than
# duplicated.
is_account_locked = _is_locked


def record_failed_attempt(db: Session, user: User, request: Request | None, event_type: str) -> bool:
    """Increment the shared per-account lockout counter and lock the account
    if it crosses the threshold. Returns True if this call just locked the
    account.

    A9 fix (30 Sep 2026 review): previously only used by login() below for a
    wrong password -- routes_auth.py's two_factor_verify_login now calls this
    too for a wrong 2FA code, so an attacker who already has the password but
    not the second factor trips the same lockout as one guessing the
    password itself, instead of being able to brute-force TOTP/backup codes
    with only a shared 10/minute IP limit standing in the way.
    """
    # A lock that has run out starts a fresh count (13 Oct 2026). Without
    # this the count stays at five or more after the lock expires, and since
    # a correct password no longer clears it (see login()), one mistyped
    # two-factor code would lock the owner out for another fifteen minutes.
    # Five guesses per lock window, as before; the bypass stays closed.
    if user.locked_until and not _is_locked(user):
        reset_lockout(user)
    user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
    if user.failed_login_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
        user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=lockout_minutes_for_role(user.role))
        log_audit_event(
            db,
            f"{event_type}.locked",
            user_id=user.id,
            request=request,
            details={"failedAttempts": user.failed_login_attempts},
        )
        db.commit()
        return True
    log_audit_event(
        db,
        event_type,
        user_id=user.id,
        request=request,
        details={"failedAttempts": user.failed_login_attempts},
    )
    db.commit()
    return False


def reset_lockout(user: User) -> None:
    if user.failed_login_attempts or user.locked_until:
        user.failed_login_attempts = 0
        user.locked_until = None


# ---------------------------------------------------------------------------
# Wrong passwords per address (R3-1, 7 Dec 2026). See models.SignInFailure.
# ---------------------------------------------------------------------------


def sign_in_address(request: Request | None) -> str:
    """The address a sign-in attempt is counted against: the trusted client
    address, an IPv6 caller's /64 (rate_limit.address_key)."""
    return get_real_client_ip(request) if request is not None else UNIDENTIFIED_CLIENT_KEY


def _now() -> datetime:
    return datetime.now(timezone.utc)


def address_lock(db: Session, user: User, address: str) -> SignInFailure | None:
    """This address's lock on this account, if one is running."""
    row = db.query(SignInFailure).filter(SignInFailure.user_id == user.id, SignInFailure.address_key == address).first()
    if row is None or row.locked_until is None or _aware_utc(row.locked_until) <= _now():
        return None
    return row


def _minutes_until(when: datetime) -> int:
    return max(1, math.ceil((_aware_utc(when) - _now()).total_seconds() / 60))


def _add_one_failure(db: Session, user: User, address: str) -> int:
    """One more wrong password from this address, counted in the database
    itself (an insert that adds one on conflict), so two at the same moment
    both count. Returns the new count."""
    insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    now = _now()
    window_start = now - timedelta(minutes=WRONG_PASSWORD_WINDOW_MINUTES)
    statement = (
        insert(SignInFailure)
        .values(id=uuid_str(), user_id=user.id, address_key=address, failed_count=1, updated_at=now)
        .on_conflict_do_update(
            index_elements=["user_id", "address_key"],
            # A count with no wrong password for a whole window starts again
            # (NEW-R3S2-1): four guesses a month ago are not four guesses now.
            set_={
                "failed_count": case(
                    (SignInFailure.updated_at < window_start, 1), else_=SignInFailure.failed_count + 1
                ),
                "updated_at": now,
            },
        )
        .returning(SignInFailure.failed_count)
    )
    return int(db.execute(statement).scalar_one())


def record_password_failure(db: Session, user: User, request: Request | None) -> int | None:
    """Count a wrong password against this account from this address. Five
    lock this address out of the account for the role's lock length.
    ACCOUNT_LOCK_AFTER_WRONG_PASSWORDS from all addresses together within
    WRONG_PASSWORD_WINDOW_MINUTES lock the account itself, for the same
    length, and every address's count then starts again (NEW-R3S2-1): a lock
    that has run out starts a fresh count, as it always has, so neither the
    owner's next typo nor one more guess relocks it at once. Returns the
    lock's minutes when this attempt began one, else None. Commits."""
    address = sign_in_address(request)
    now = _now()
    minutes = lockout_minutes_for_role(user.role)
    # A lock that has run out starts a fresh count, as on the account
    # (record_failed_attempt); and its row is no longer worth keeping.
    db.query(SignInFailure).filter(
        SignInFailure.user_id == user.id,
        SignInFailure.locked_until.isnot(None),
        SignInFailure.locked_until <= now,
    ).delete(synchronize_session=False)
    count = _add_one_failure(db, user, address)

    # Every address together, in the window: guessing spread thin across
    # many networks, each staying under five. One address counts at most five
    # however far its own count has run (requests sent at once all pass its
    # lock check before the password is checked), so one network alone never
    # locks the owner out everywhere (R3-1).
    counted = case(
        (SignInFailure.failed_count > MAX_FAILED_LOGIN_ATTEMPTS, MAX_FAILED_LOGIN_ATTEMPTS),
        else_=SignInFailure.failed_count,
    )
    recent = (
        db.query(func.coalesce(func.sum(counted), 0))
        .filter(
            SignInFailure.user_id == user.id,
            SignInFailure.updated_at >= now - timedelta(minutes=WRONG_PASSWORD_WINDOW_MINUTES),
        )
        .scalar()
    )
    if recent >= ACCOUNT_LOCK_AFTER_WRONG_PASSWORDS and not _is_locked(user):
        user.locked_until = now + timedelta(minutes=minutes)
        db.query(SignInFailure).filter(SignInFailure.user_id == user.id).delete(synchronize_session=False)
        log_audit_event(db, "auth.login.failed.locked", user_id=user.id, request=request, details={"failedAttempts": count})
        log_audit_event(
            db, "auth.login.locked_many_addresses", user_id=user.id, request=request,
            details={"wrongPasswords": int(recent)},
        )
        db.commit()
        return minutes

    if count < MAX_FAILED_LOGIN_ATTEMPTS:
        log_audit_event(db, "auth.login.failed", user_id=user.id, request=request, details={"failedAttempts": count})
        db.commit()
        return None

    db.query(SignInFailure).filter(
        SignInFailure.user_id == user.id,
        SignInFailure.address_key == address,
        SignInFailure.locked_until.is_(None),
    ).update({SignInFailure.locked_until: now + timedelta(minutes=minutes)}, synchronize_session=False)
    log_audit_event(db, "auth.login.failed.locked", user_id=user.id, request=request, details={"failedAttempts": count})
    db.commit()
    return minutes


def clear_address_failures(db: Session, user: User, request: Request | None) -> None:
    """A complete sign-in from an address clears that address's count. Other
    addresses keep theirs: a sign-in by the owner from home does not let the
    guesser at school start again. The caller commits."""
    db.query(SignInFailure).filter(
        SignInFailure.user_id == user.id, SignInFailure.address_key == sign_in_address(request)
    ).delete(synchronize_session=False)


def clear_all_sign_in_locks(db: Session, user: User) -> None:
    """Every lock and count on the account, its own and every address's: what
    Unlock, a password reset and a new sign-in slip do. The caller commits."""
    reset_lockout(user)
    db.query(SignInFailure).filter(SignInFailure.user_id == user.id).delete(synchronize_session=False)


def address_locked_user_ids(db: Session) -> set[str]:
    """Every account some address is locked out of right now, in one query
    (for the People list's Locked chips)."""
    rows = db.query(SignInFailure.user_id).filter(SignInFailure.locked_until > _now()).distinct()
    return {user_id for (user_id,) in rows}


def is_locked_anywhere(db: Session, user: User) -> bool:
    """Locked for everyone, or for at least one address: what Unlock opens and
    what the Locked Out lists show."""
    if _is_locked(user):
        return True
    return (
        db.query(SignInFailure.id)
        .filter(SignInFailure.user_id == user.id, SignInFailure.locked_until > _now())
        .first()
        is not None
    )


def minutes_left_anywhere(db: Session, user: User) -> int:
    """The longest lock still running on the account, in whole minutes."""
    ends = [user.locked_until] if _is_locked(user) else []
    ends += [
        until
        for (until,) in db.query(SignInFailure.locked_until).filter(
            SignInFailure.user_id == user.id, SignInFailure.locked_until > _now()
        )
    ]
    return max((_minutes_until(e) for e in ends), default=0)


def unlock_account(db: Session, target: User, *, actor: User, request: Request | None) -> bool:
    """Open a locked account before its lock runs out (A-021) -- a teacher
    for their own student, a school admin for their own school's teachers and
    students (the callers check who may). Changes nothing else: not the
    password, not the sessions.

    Only a lock that is running is cleared. An account that is not locked is
    left exactly as it is, including a count of one to four wrong passwords:
    clearing that would let anyone with this action wipe the count before
    every fifth guess, and the lock would never come. Returns whether a lock
    was cleared; the caller commits.

    Two audit rows when it does, as an admin's password reset writes: one on
    the actor's trail (who, to whom), one on the account owner's, because it
    is a security event on THEIR account (it names the role, not the person).
    """
    if not is_locked_anywhere(db, target):
        return False
    clear_all_sign_in_locks(db, target)
    log_audit_event(
        db,
        "roster.person_unlocked",
        user_id=actor.id,
        request=request,
        details={"targetUserId": target.id, "role": target.role},
    )
    log_audit_event(db, "auth.unlocked_by_staff", user_id=target.id, details={"byRole": actor.role})
    return True


def _school_name(db: Session, school_id: str | None) -> str | None:
    """Human-readable school name for display only (the workspace footer,
    and a school admin's own label, "<School> Admin" -- see frontend
    lib/pageTitle.ts's roleLabel()). Never used for authorization; schoolId
    remains the real tenant anchor everywhere else."""
    if not school_id:
        return None
    school = db.query(School).filter(School.id == school_id).first()
    return school.name if school else None


def public_profile_photo_url(user: User, stored_photo: str | None) -> str | None:
    if not stored_photo:
        return None
    if isinstance(stored_photo, str) and stored_photo.startswith("data:"):
        return f"/api/auth/profile-photo/{user.id}"
    return stored_photo


def user_login_id(user: User, student: Student | None = None, teacher: Teacher | None = None) -> str | None:
    if user.email:
        return user.email
    if user.phone:
        return user.phone
    if student and student.student_code:
        return student.student_code
    if teacher and teacher.teacher_code:
        return teacher.teacher_code
    return None


def user_payload(db: Session, user: User) -> dict:
    # Speed: joinedload(...School) folds the "what's this school called"
    # lookup into the SAME query as the role-profile row (one round trip to
    # Postgres instead of two sequential ones) -- shaves a full network hop
    # off every login response. Login latency is otherwise dominated by
    # bcrypt's deliberately-slow hash check (unavoidable, security-required)
    # and network RTT, so trimming avoidable extra round trips like this one
    # is where real speed is actually won at the application layer.
    student = None
    teacher = None

    if user.role == "STUDENT":
        student = (
            db.query(Student)
            .options(joinedload(Student.school))
            .filter(Student.user_id == user.id)
            .first()
        )

    if user.role == "TEACHER":
        teacher = (
            db.query(Teacher)
            .options(joinedload(Teacher.school))
            .filter(Teacher.user_id == user.id)
            .first()
        )

    school_admin = None
    if user.role == "ADMIN":
        # SUPER_ADMIN deliberately excluded: platform-wide, not tied to one
        # school, so it has no SchoolAdmin row to look up.
        school_admin = (
            db.query(SchoolAdmin)
            .options(joinedload(SchoolAdmin.school))
            .filter(SchoolAdmin.user_id == user.id)
            .first()
        )

    data = {
        "id": user.id,
        "fullName": user.full_name,
        "role": user.role,
        "email": user.email,
        "phone": user.phone,
        "loginId": user_login_id(user, student, teacher),
        "isActive": user.is_active,
        "profilePhotoUrl": public_profile_photo_url(user, user.photo_url),
        "twoFactorEnabled": bool(user.totp_enabled),
        # A1 fix: lets the frontend redirect straight to the change-password
        # flow instead of surfacing a raw 403 from the first blocked API
        # call. See dependencies.py's MUST_CHANGE_PASSWORD_ROLES for the
        # server-side enforcement this mirrors.
        "mustChangePassword": bool(user.must_change_password),
    }

    if student:
        data["profilePhotoUrl"] = public_profile_photo_url(user, student.photo_url or user.photo_url)
        data["student"] = {
            "id": student.id,
            "schoolId": student.school_id,
            "schoolName": student.school.name if student.school else None,
            "studentCode": student.student_code,
            "customId": student.custom_id,
            "photoUrl": public_profile_photo_url(user, student.photo_url),
            "signatureUrl": student.signature_url,
            "className": student.class_name,
            "section": student.section,
        }

    if teacher:
        data["profilePhotoUrl"] = public_profile_photo_url(user, teacher.photo_url or user.photo_url)
        data["teacher"] = {
            "id": teacher.id,
            "schoolId": teacher.school_id,
            "schoolName": teacher.school.name if teacher.school else None,
            "teacherCode": teacher.teacher_code,
            "photoUrl": public_profile_photo_url(user, teacher.photo_url),
            "signatureUrl": teacher.signature_url,
            "designation": teacher.designation,
            "subjectSpecialization": teacher.subject_specialization,
        }

    if school_admin:
        data["admin"] = {
            "id": school_admin.id,
            "schoolId": school_admin.school_id,
            "schoolName": school_admin.school.name if school_admin.school else None,
        }

    # The school's logo (#202), for every role that belongs to a school.
    from app.services.school_logo_service import logo_url

    school = (student or teacher or school_admin).school if (student or teacher or school_admin) else None
    data["schoolLogoUrl"] = logo_url(school)

    return data


def login(
    db: Session,
    identifier: str,
    password: str,
    request: Request | None = None,
    sign_in_as: str | None = None,
) -> dict:
    """Sign someone in.

    `sign_in_as` is the way in chosen on the sign-in page ("STUDENT",
    "TEACHER" or "ADMIN"). When it is given, only that kind of account is
    let in through it: see the check after the password below. None means
    the caller did not say (a page loaded before this existed, mid-deploy),
    and the account's own role decides, as it always did. What was chosen is
    written beside every accepted password in the audit trail, so the day
    nothing arrives without it is visible, and the field can then be
    required.
    """
    chosen_way_in = {"signInAs": sign_in_as} if sign_in_as is not None else None
    cleaned_identifier = identifier.strip() if identifier else ""
    # Case-insensitive but exact -- deliberately not ilike(). ilike() treats
    # a raw, unescaped identifier as a SQL LIKE pattern, so a login attempt
    # containing "%" or "_" would be interpreted as a wildcard against every
    # email/code in the table instead of matched literally.
    lowered_identifier = cleaned_identifier.lower()
    user = db.query(User).filter(
        (func.lower(User.email) == lowered_identifier) | (User.phone == cleaned_identifier)
    ).first()

    if not user:
        student = db.query(Student).filter(func.lower(Student.student_code) == lowered_identifier).first()
        user = student.user if student else None

    if not user:
        teacher = db.query(Teacher).filter(func.lower(Teacher.teacher_code) == lowered_identifier).first()
        user = teacher.user if teacher else None

    if not user:
        # A7 fix (30 Sep 2026 review): a nonexistent identifier used to
        # return immediately here, skipping bcrypt entirely, while a real
        # account always ran a bcrypt verify first (a deliberately slow,
        # ~100ms+ operation) -- proven by test, the two cases were
        # trivially distinguishable by response time alone, letting an
        # attacker enumerate valid identifiers without needing a different
        # status code or message. Running the same dummy bcrypt verify here
        # equalizes the timing of both code paths.
        #
        # The connection goes back to the pool first, as on the path below
        # (Phase 6 Batch 2): the check can wait its turn for up to a minute
        # (security.password_gate), and nothing here needs the database
        # until it is over.
        db.commit()
        verify_dummy_password()
        api_error(401, "INVALID_CREDENTIALS", "Those sign-in details don't match. Please check them and try again.")

    if _is_locked(user):
        log_audit_event(db, "auth.login.blocked_locked", user_id=user.id, request=request)
        db.commit()
        api_error(423, "ACCOUNT_LOCKED", lockout_message(user.role, minutes=lock_minutes_left(user), just_locked=False))
    # This address locked out of this account (R3-1). Said in the same words:
    # to whoever is at this address, the account is locked.
    held = address_lock(db, user, sign_in_address(request))
    if held is not None:
        log_audit_event(db, "auth.login.blocked_locked", user_id=user.id, request=request, details={"address": True})
        db.commit()
        api_error(
            423, "ACCOUNT_LOCKED", lockout_message(user.role, minutes=_minutes_until(held.locked_until), just_locked=False)
        )

    # The hash this sign-in is proven against, kept as its own value. Every
    # commit below expires `user`, and its next attribute read reloads the
    # row -- so reading user.password_hash again at the bottom would bind the
    # new session to whatever password the account has BY THEN. If the
    # owner replaced the password while this request was busy hashing, that
    # would be a session under the new password for someone who only ever
    # knew the old one. The token is issued under the hash that was checked.
    verified_hash = user.password_hash
    # The database connection goes back to the pool before the password is
    # checked (Phase 6 Batch 2, NEW-P6-1). The check takes about 1.7 s of
    # CPU on production and can wait up to a minute for its turn
    # (security.password_gate); holding a connection through all that is
    # what ran the pool dry when a class signed in together (the 31st child
    # got a 500). Nothing is pending here -- the lock branches above commit
    # and leave -- and none of the reads above locks a row. The commit
    # expires `user`, which is why the hash is kept as verified_hash: the
    # lines below reload the account as it is AFTER the check.
    db.commit()
    # A first-password hash is cheaper (P5-D4); this keeps every attempt at
    # the cost of at least one full verify (security.verify_sign_in_password).
    if not verify_sign_in_password(password, verified_hash):
        locked_for = record_password_failure(db, user, request)
        if locked_for:
            api_error(423, "ACCOUNT_LOCKED", lockout_message(user.role, minutes=locked_for))
        api_error(401, "INVALID_CREDENTIALS", "Those sign-in details don't match. Please check them and try again.")

    # The password was right against the hash the account had when this
    # sign-in began. If it has changed since (the owner in another tab, an
    # admin's reset), this is a sign-in with a password the account no longer
    # has, and it is told so (R6-3, 22 Dec 2026). It used to go on: answered
    # as signed in, recorded as "Signed In" and listed as a device, for a
    # session whose first request was refused. Read under the row lock a
    # password change takes, held until the session is written, so one of
    # the two always sees the other. Nothing is counted against the account:
    # what was typed was right when it was typed.
    db.refresh(user, with_for_update=True)
    if user.password_hash != verified_hash:
        db.rollback()
        api_error(401, "INVALID_CREDENTIALS", "Those sign-in details don't match. Please check them and try again.")

    # A correct password does NOT clear the failed-attempt count (13 Oct
    # 2026). It used to, right here, and that let anyone holding an
    # account's password sidestep the two-factor lockout: four wrong codes,
    # a fresh password step to wipe the count, four more, for ever. The count
    # now clears only when a sign-in is complete -- a session issued, below
    # for an account without two-factor, in two_factor_verify_login
    # (routes_auth.py) for one with it. A legitimate holder loses nothing:
    # their next complete sign-in clears it as before.

    if not user.is_active:
        # The password was right, so this is the account's owner: say who
        # can reactivate it for someone in their role, not "the admin" --
        # which, for an admin, is nobody.
        api_error(
            403,
            "ACCOUNT_INACTIVE",
            f"This account is inactive. Please ask {who_can_help(user.role)} to reactivate it.",
        )

    # A school the Super Admin has suspended (#211): its people can't sign
    # in. After the password check, like the line above, so it tells only
    # the account's owner.
    from app.services.school_status import SUSPENDED_MESSAGE, school_is_suspended

    if school_is_suspended(db, user):
        api_error(403, "SCHOOL_SUSPENDED", SUSPENDED_MESSAGE)

    # Right details, wrong way in (4 Oct 2026). Until now the choice on the
    # sign-in page only changed its wording: an admin's details under
    # "Teacher" went on to the two-factor step and into the admin workspace.
    # Each way in now takes only its own kind of account. This sits AFTER the
    # password check on purpose: a wrong password gets the one sentence it
    # always got, whatever was chosen, so the page cannot be used to learn
    # what kind of account an address belongs to. And it sits BEFORE the
    # second factor and the session: nothing is issued, not even a challenge.
    #
    # One thing to know when reading the audit trail: this event means the
    # PASSWORD WAS RIGHT. Someone who holds a password but not its second
    # factor can produce it without ever producing a success.
    expected_way_in = WAY_IN_FOR_ROLE.get(user.role)
    if sign_in_as is not None and sign_in_as != expected_way_in:
        log_audit_event(
            db,
            "auth.login.wrong_way_in",
            user_id=user.id,
            request=request,
            details={"chosen": sign_in_as, "accountUses": expected_way_in},
        )
        db.commit()
        api_error(403, "WRONG_SIGN_IN_TAB", wrong_way_in_message(user.role), {"signInAs": expected_way_in})

    if user.totp_enabled:
        # Password was correct, but a second factor is required before a
        # real access token is issued -- logged as its own event, distinct
        # from auth.login.success below, so an audit trail can show a
        # password-correct-but-2FA-pending step separately from a fully
        # completed sign-in (see two_factor_verify_login in routes_auth.py
        # for the event logged once the second factor actually clears).
        log_audit_event(db, "auth.login.password_ok_awaiting_2fa", user_id=user.id, request=request, details=chosen_way_in)
        db.commit()
        return {
            "twoFactorRequired": True,
            "challengeToken": create_two_factor_challenge_token(user.id, password_hash=verified_hash),
            "tokenType": "Bearer",
        }

    reset_lockout(user)
    clear_address_failures(db, user, request)
    session_id = start_session(db, user, request=request)
    log_audit_event(db, "auth.login.success", user_id=user.id, request=request, details=chosen_way_in)
    db.commit()
    token = create_access_token(user.id, user.role, session_id=session_id, password_hash=verified_hash)
    return {
        "accessToken": token,
        "tokenType": "Bearer",
        "user": user_payload(db, user),
    }


def export_user_data(db: Session, user: User) -> dict:
    """Everything the platform holds that's actually *about* this one user --
    the "download my data" self-service export (2026-08-19 security
    hardening, data protection Task #61). Deliberately excludes secrets that
    exist in the schema but aren't meaningfully "the user's data" to hand
    back to them: password_hash, totp_secret/totp_pending_secret, and
    hashed backup codes are all one-way hashes the user already knows the
    plaintext of (or, for backup codes, already saw once at generation
    time) -- returning the hash itself would expose nothing useful and
    would be a strange thing to put in a downloadable file.

    Scoped strictly to this user's own rows -- a student's export never
    includes another student's data, and an ADMIN's export is their own
    account only, not their whole school's roster (that's a different,
    not-yet-built bulk-export feature with a different authorization
    story, same reasoning as session_service.py's revoke_session
    docstring)."""
    from app.models import AuditLog, UserSession

    student = db.query(Student).filter(Student.user_id == user.id).first() if user.role == "STUDENT" else None
    teacher = db.query(Teacher).filter(Teacher.user_id == user.id).first() if user.role == "TEACHER" else None
    school_admin = (
        db.query(SchoolAdmin).filter(SchoolAdmin.user_id == user.id).first() if user.role == "ADMIN" else None
    )

    data: dict = {
        "exportedAt": datetime.now(timezone.utc).isoformat(),
        "account": {
            "id": user.id,
            "fullName": user.full_name,
            "email": user.email,
            "phone": user.phone,
            "role": user.role,
            "isActive": user.is_active,
            "twoFactorEnabled": bool(user.totp_enabled),
            "createdAt": user.created_at.isoformat() if user.created_at else None,
            "lastActiveAt": user.last_active_at.isoformat() if user.last_active_at else None,
        },
    }

    if student:
        data["studentProfile"] = {
            "schoolId": student.school_id,
            "schoolName": _school_name(db, student.school_id),
            "studentCode": student.student_code,
            "customId": student.custom_id,
            "className": student.class_name,
            "section": student.section,
            "admissionDate": student.admission_date,
            "dob": student.dob,
            "gender": student.gender,
            "bloodGroup": student.blood_group,
            "presentAddress": student.present_address,
            "permanentAddress": student.permanent_address,
            "fatherName": student.father_name,
            "fatherOccupation": student.father_occupation,
            "fatherMobile": student.father_mobile,
            "fatherEmail": student.father_email,
            "fatherWhatsapp": student.father_whatsapp,
            "motherName": student.mother_name,
            "motherOccupation": student.mother_occupation,
            "motherMobile": student.mother_mobile,
            "motherEmail": student.mother_email,
            "motherWhatsapp": student.mother_whatsapp,
        }

    if teacher:
        data["teacherProfile"] = {
            "schoolId": teacher.school_id,
            "schoolName": _school_name(db, teacher.school_id),
            "teacherCode": teacher.teacher_code,
            "designation": teacher.designation,
            "subjectSpecialization": teacher.subject_specialization,
            "qualification": teacher.qualification,
            "joiningDate": teacher.joining_date,
            "address": teacher.address,
            "notes": teacher.notes,
        }

    if school_admin:
        data["adminProfile"] = {
            "schoolId": school_admin.school_id,
            "schoolName": _school_name(db, school_admin.school_id),
        }

    # Capped at the 200 most recent rows each -- a genuinely complete export
    # for a long-lived account could otherwise be unbounded; this is a
    # "your recent activity and access history" export, not a full
    # unbounded database dump, matching the surface already visible to the
    # user themselves via GET /auth/sessions.
    sessions = (
        db.query(UserSession)
        .filter(UserSession.user_id == user.id)
        .order_by(UserSession.created_at.desc())
        .limit(200)
        .all()
    )
    data["loginSessions"] = [
        {
            "ipAddress": s.ip_address,
            "userAgent": s.user_agent,
            "createdAt": s.created_at.isoformat() if s.created_at else None,
            "lastSeenAt": s.last_seen_at.isoformat() if s.last_seen_at else None,
            "revokedAt": s.revoked_at.isoformat() if s.revoked_at else None,
        }
        for s in sessions
    ]

    audit_rows = (
        db.query(AuditLog)
        .filter(AuditLog.user_id == user.id)
        .order_by(AuditLog.created_at.desc())
        .limit(200)
        .all()
    )
    data["accountActivity"] = [
        {
            "eventType": row.event_type,
            "ipAddress": row.ip_address,
            "createdAt": row.created_at.isoformat() if row.created_at else None,
        }
        for row in audit_rows
    ]

    return data


def force_logout_user(db: Session, user: User, request: Request | None = None) -> None:
    """Invalidate every access token already issued to this user."""
    user.session_invalidated_at = datetime.now(timezone.utc)
    revoke_all_sessions_for_user(db, user.id)
    log_audit_event(db, "auth.logout_all_sessions", user_id=user.id, request=request)
    db.commit()
