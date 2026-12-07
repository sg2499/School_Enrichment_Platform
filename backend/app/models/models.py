"""Phase 1 model set: identity, roles, and the multi-tenant School anchor.

Scope discipline (deliberate, Phase 1 exit gate is "login, roles, and
deployment work end to end -- no real curriculum yet"): this file
intentionally does NOT include the Board/Curriculum Version/Class/Subject
Group/Board Course/Chapter/Concept Lesson/Learning Activity hierarchy, the
Assignment/Attempt lifecycle, or the assessment engine. Those are Phase 2
(Curriculum Studio) and Phase 3 (five-day learning loop) work, per
IMPLEMENTATION_ROADMAP.md and PHASE_0_CODE_AUDIT.md's Replace bucket --
building them now, before the curriculum shape is actually in use, would
mean guessing at a schema instead of designing it against real content.

Provenance against PHASE_0_CODE_AUDIT.md:
- User: Retain as-is (MathPath's app/models/models.py).
- School: new -- not in MathPath at all. Every table that references a
  student/teacher/class must ultimately scope to a school_id (multi-tenant
  discipline, ENGINEERING_OPERATING_SYSTEM.md Section 5) -- this is the
  root of that scoping, so it has to exist before Student/Teacher do.
- Student / Teacher: Refactor. Dropped current_module_id/current_level_id
  (pointed at MathPath's DPS curriculum, no equivalent here). Added
  school_id. Kept the generic profile/parent-contact fields as-is --
  useful for any school's student records, not Abacus-specific.
- AuditLog: Retain as-is, minus the attempt_id column (no Attempt table
  exists yet in Phase 1 -- re-added in Phase 3 when it does).
- SchoolAdmin: new (17 Aug 2026, Phase 1 exit-gate work) -- ADMIN is the one
  role with no dedicated profile table, so before this there was no way to
  record which school an admin actually administers (Student/Teacher already
  carry school_id on their own rows). Mirrors the Student/Teacher pattern
  exactly rather than bolting a school_id onto User directly, so a future
  "admin manages multiple schools" scenario needs no further schema change --
  just another row. SUPER_ADMIN (platform operator, not tied to one school)
  deliberately has no SchoolAdmin row, same way School itself has no owner
  column.
"""
import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, false, func
from sqlalchemy.orm import deferred, relationship

from app.core.totp_crypto import decrypt_totp_secret, encrypt_totp_secret
from app.database import Base


def uuid_str() -> str:
    return str(uuid.uuid4())


class School(Base):
    __tablename__ = "schools"
    id = Column(String, primary_key=True, default=uuid_str)
    name = Column(String(255), nullable=False)
    board = Column(String(30), nullable=True)  # "CBSE" | "ICSE" -- free text for now, no enum lock-in yet
    city = Column(String(150), nullable=True)
    state = Column(String(150), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    # A test school (#251, 30 Nov 2026): a Krama demo or rehearsal school
    # rather than a real one. Off for every school unless a Super Admin marks
    # it with scripts/mark_test_school.py, which writes an audit event. It
    # changes nothing a school's own people see: it is what the destructive
    # scripts (remove_unused_people.py, remove_test_assignments.py) require
    # before they touch a school, so a name match is never permission enough.
    is_test = Column(Boolean, default=False, server_default=false(), nullable=False)
    # The start of every sign-in code at the school (#274, 4 Dec 2026):
    # STU-KICS-0001, TCH-KICS-0001, and codes the school types itself,
    # KICS-0412. 2 to 6 capital letters, unique on Krama, never STU or TCH.
    # Set by the Super Admin in Add School; filled in for existing schools by
    # migration a3d7c5e9f214. Nullable only so a school row can exist before
    # one is given (services/code_prefix.ensure_prefix gives it one before
    # its first code). Changing it never rewrites a code already issued.
    code_prefix = Column(String(6), nullable=True)
    # The school's logo (#202, 26 Oct 2026): uploaded by its admin, kept as a
    # PNG data URL like profile photos are, and served by
    # /api/schools/{id}/logo to the school's own people. Deferred, so the
    # many queries that load a school for its name don't carry the image.
    logo_data = deferred(Column(Text, nullable=True))
    logo_updated_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (Index("uq_schools_code_prefix", "code_prefix", unique=True),)


class User(Base):
    __tablename__ = "users"
    id = Column(String, primary_key=True, default=uuid_str)
    full_name = Column(String(150), nullable=False)
    email = Column(String(150), unique=True, nullable=True)
    phone = Column(String(20), unique=True, nullable=True)
    photo_url = Column(Text, nullable=True)
    password_hash = Column(Text, nullable=False)
    password_changed_at = Column(DateTime(timezone=True), nullable=True)
    # Lightweight session-revocation mechanism: any access token issued
    # (iat) before this timestamp is rejected in get_current_user(), the
    # same way password_changed_at already invalidates old tokens on a
    # password change. Lets an admin (or the user themselves) force-logout
    # every active session without requiring a password reset first.
    session_invalidated_at = Column(DateTime(timezone=True), nullable=True)
    role = Column(String(30), nullable=False)  # "ADMIN" | "TEACHER" | "STUDENT" (+ "SUPER_ADMIN")
    is_active = Column(Boolean, default=True, nullable=False)
    last_active_at = Column(DateTime(timezone=True), nullable=True)
    # Optional TOTP-based 2FA, gated to ADMIN/SUPER_ADMIN in the API layer.
    # totp_secret is only set once setup is confirmed via a correct code;
    # a pending/unconfirmed secret lives in totp_pending_secret so a user
    # who never finishes setup can't be locked into a half-configured
    # state. Backup codes are stored hashed, never in plaintext.
    #
    # Encrypted at rest since 1 Oct 2026 (A6 review remainder): the DB
    # columns are still named totp_secret / totp_pending_secret, but they
    # hold Fernet tokens, mapped here to the private _..._ciphertext
    # attributes. The public totp_secret / totp_pending_secret names are
    # the properties defined below this column list, which encrypt on set
    # and decrypt on get (app/core/totp_crypto.py) -- so every existing
    # caller (routes_auth.py's 2FA setup/enable/disable/verify-login, the
    # test fixtures that pre-enrol 2FA via User(totp_secret=...)) reads and
    # writes plaintext exactly as before, and no code path can write
    # plaintext to the column. A value that can't be decrypted raises
    # TotpSecretDecryptionError; it is never treated as "no secret".
    # Querying/filtering on these columns is not supported (nothing does,
    # and a ciphertext comparison would be meaningless anyway).
    _totp_secret_ciphertext = Column("totp_secret", Text, nullable=True)
    _totp_pending_secret_ciphertext = Column("totp_pending_secret", Text, nullable=True)
    totp_enabled = Column(Boolean, default=False, nullable=False)
    totp_backup_codes_json = Column(Text, nullable=True)
    # Per-account lockout (2026-08-19 security hardening): the existing
    # slowapi rate limit on /auth/login is per-IP, so a credential-stuffing
    # attempt spread across many IPs (or targeting one account from a school
    # network shared with legitimate users) sails straight through it. This
    # tracks failed attempts on the account itself, independent of source.
    # Reset to 0 on any successful login; failed_login_attempts is not
    # itself proof of an attack until it crosses the threshold in
    # auth_service.py's login(), at which point locked_until is set.
    # Since R3-1 (7 Dec 2026) wrong PASSWORDS are counted per address in
    # sign_in_failures (SignInFailure); these two columns now count wrong
    # two-factor codes, and hold the account-wide lock (many wrong passwords
    # across addresses within an hour, or five wrong codes).
    failed_login_attempts = Column(Integer, default=0, nullable=False)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    # A1 fix (30 Sep 2026 security/DPDP review): True while the account's
    # password is one somebody else issued -- at creation, by a bulk upload,
    # or by an admin's reset -- and its owner has not yet replaced it.
    # dependencies.py's get_current_user() refuses everything while it is
    # set except changing the password, reading one's own profile, and
    # signing out (MUST_CHANGE_PASSWORD_EXEMPT_PATHS), for every role --
    # teachers and students since 3 Oct 2026.
    # Cleared only by the owner changing the password themselves.
    must_change_password = Column(Boolean, default=False, nullable=False)
    # A9 fix: the last TOTP step (30-second window) that was successfully
    # consumed at login, so the exact same code can't be replayed a second
    # time within its own validity window (pyotp's verify() alone has no
    # memory of what it already accepted).
    totp_last_used_step = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # --- TOTP secrets: plaintext in Python, Fernet ciphertext in the DB ---
    # (see the comment on _totp_secret_ciphertext above)

    @property
    def totp_secret(self) -> str | None:
        stored = self._totp_secret_ciphertext
        return None if stored is None else decrypt_totp_secret(stored)

    @totp_secret.setter
    def totp_secret(self, value: str | None) -> None:
        self._totp_secret_ciphertext = None if value is None else encrypt_totp_secret(value)

    @property
    def totp_pending_secret(self) -> str | None:
        stored = self._totp_pending_secret_ciphertext
        return None if stored is None else decrypt_totp_secret(stored)

    @totp_pending_secret.setter
    def totp_pending_secret(self, value: str | None) -> None:
        self._totp_pending_secret_ciphertext = None if value is None else encrypt_totp_secret(value)


class Student(Base):
    __tablename__ = "students"
    id = Column(String, primary_key=True, default=uuid_str)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    school_id = Column(String, ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False, index=True)

    student_code = Column(String(50), unique=True, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)

    custom_id = Column(String(80), unique=True, nullable=True)
    teacher_id = Column(String, ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True, index=True)
    admission_date = Column(String(30), nullable=True)
    dob = Column(String(30), nullable=True)
    gender = Column(String(30), nullable=True)
    blood_group = Column(String(30), nullable=True)
    photo_url = Column(Text, nullable=True)
    signature_url = Column(Text, nullable=True)

    present_address = Column(Text, nullable=True)
    permanent_address = Column(Text, nullable=True)
    class_name = Column(String(50), nullable=True)
    section = Column(String(50), nullable=True)
    # #210 (29 Oct 2026): the roll number the school gives the student in
    # their section, from the school setup sheet; lists and sign-in slips
    # follow it. Unique within a section, checked by the setup import.
    roll_number = Column(String(20), nullable=True)
    # Normalized standard, added 20 Aug 2026 for the teacher-assignment/
    # Practice Overview scale-safety work -- see
    # app/models/teacher_assignment.py's module docstring. Deliberately
    # additive: class_name stays exactly as-is and every existing query that
    # reads it keeps working unchanged. Nullable because it is backfilled
    # best-effort from class_name (see the migration that adds this column)
    # and a school's curriculum content -- and therefore its ClassLevel rows
    # -- may not cover every standard a student's class_name implies yet.
    class_level_id = Column(String, ForeignKey("class_levels.id", ondelete="SET NULL"), nullable=True, index=True)

    father_name = Column(String(150), nullable=True)
    father_occupation = Column(String(150), nullable=True)
    father_mobile = Column(String(30), nullable=True)
    father_email = Column(String(150), nullable=True)
    father_whatsapp = Column(String(30), nullable=True)
    mother_name = Column(String(150), nullable=True)
    mother_occupation = Column(String(150), nullable=True)
    mother_mobile = Column(String(30), nullable=True)
    mother_email = Column(String(150), nullable=True)
    mother_whatsapp = Column(String(30), nullable=True)

    school = relationship("School")
    user = relationship("User")
    assigned_teacher = relationship("Teacher", foreign_keys=[teacher_id])
    class_level = relationship("ClassLevel")


class Teacher(Base):
    __tablename__ = "teachers"
    id = Column(String, primary_key=True, default=uuid_str)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    school_id = Column(String, ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False, index=True)

    teacher_code = Column(String(50), unique=True, nullable=False)
    designation = Column(String(120), nullable=True)
    subject_specialization = Column(String(150), nullable=True)
    qualification = Column(String(150), nullable=True)
    joining_date = Column(String(30), nullable=True)
    address = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    photo_url = Column(Text, nullable=True)
    signature_url = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)

    school = relationship("School")
    user = relationship("User")


class SchoolAdmin(Base):
    __tablename__ = "school_admins"
    id = Column(String, primary_key=True, default=uuid_str)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    school_id = Column(String, ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False, index=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    school = relationship("School")
    user = relationship("User")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(String, primary_key=True, default=uuid_str)
    user_id = Column(String, ForeignKey("users.id"), nullable=True, index=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=True, index=True)
    event_type = Column(String(100), nullable=False)
    event_data_json = Column(Text)
    ip_address = Column(String(100))
    user_agent = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class SignInFailure(Base):
    """Wrong passwords for one account from one address (R3-1, 7 Dec 2026).

    Before this, five wrong passwords from anywhere locked the account
    everywhere, so anyone who knew a teacher's code could keep that teacher
    out by guessing on purpose. Now each address (rate_limit.address_key: an
    IPv6 caller's /64) has its own count: five from one address lock that
    address out of the account for the role's lock length, and the owner
    can still sign in from anywhere else. The account itself locks only when
    many wrong passwords arrive from all addresses together within an hour
    (auth_service ACCOUNT_LOCK_AFTER_WRONG_PASSWORDS, NEW-R3S2-1), and an
    address's count starts again after an hour with none. Wrong two-factor codes are still
    counted on the account (users.failed_login_attempts): whoever reaches
    that step already holds the password.

    A full sign-in from an address clears that address's row; Unlock, a
    password reset and new sign-in slips clear all of an account's rows.
    """
    __tablename__ = "sign_in_failures"
    __table_args__ = (UniqueConstraint("user_id", "address_key", name="uq_sign_in_failures_user_address"),)
    id = Column(String, primary_key=True, default=uuid_str)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    address_key = Column(String(64), nullable=False)
    failed_count = Column(Integer, nullable=False, default=0, server_default="0")
    locked_until = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class UserSession(Base):
    """One row per issued login (2026-08-19 security hardening, session
    hygiene). Before this, the access token was a fully stateless JWT with a
    sliding renewal window (see core/security.py's create_access_token +
    dependencies.py's get_current_user) -- great for "an active student never
    gets logged out mid-exam", but it meant there was no way for a user (or
    an investigator, per INCIDENT_RESPONSE.md) to answer "where am I logged
    in" or revoke one specific device without nuking every session via
    /logout-all-sessions.

    id doubles as the JWT's "sid" claim -- generated once at login, carried
    forward unchanged through every sliding-renewal reissue of the token (the
    token's jti-equivalent is stable for the life of the session, only `exp`
    moves), so this table's row count tracks real logins, not every token
    refresh. A row with a NULL revoked_at is a "device" the user can see and
    end from the new Security Settings page; get_current_user() rejects any
    token whose sid maps to a revoked (or, for older tokens issued before
    this migration, absent) row the same way it already rejects tokens
    predating session_invalidated_at.
    """
    __tablename__ = "user_sessions"
    id = Column(String, primary_key=True, default=uuid_str)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    ip_address = Column(String(100))
    user_agent = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    last_seen_at = Column(DateTime(timezone=True), server_default=func.now())
    revoked_at = Column(DateTime(timezone=True), nullable=True)
