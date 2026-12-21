"""Account creation and roster management ("People").

Scope (19 Aug 2026, Shailesh, before Phase 3): SUPER_ADMIN creates ADMIN
accounts for an existing school; ADMIN creates TEACHER/STUDENT accounts for
their own school (SUPER_ADMIN can do the same for any school by passing
schoolId, mirroring Curriculum Studio's own SUPER_ADMIN-picks-a-school
pattern). A new school and its first admin are added by the Super Admin
(routes_schools_admin.py); these are the everyday, session-authenticated,
in-product endpoints a signed-in admin uses afterwards to build out their
roster.

Initial password -- **changed 30 Sep 2026, security/DPDP review, finding
A1** (superseding the 19 Aug 2026 decision this docstring used to describe):
the first-last-name pattern was proven exploitable end to end -- anyone who
knows a child's (or a freshly created ADMIN's) name and school can compute
their password, and since neither 2FA setup nor /change-password was gated
on actually replacing it, whoever logged in first could permanently take
the account over. _generate_initial_password() below now returns a random,
unguessable password instead, and every new account is created with
must_change_password=True, which dependencies.py's get_current_user()
enforces for every role (teachers and students since 3 Oct 2026): the
account can do nothing until its owner has replaced the issued password.
A generated password is deliberately NOT checked against
strong_password_issue() -- that check is about a *person* picking a
memorable-but-weak password, which doesn't apply to a random value.

A password chosen by the school (a `password` column in a bulk sheet, 3 Oct 2026) was
removed on 19 Nov 2026 with the People bulk upload: teachers and students now
come in only through the School Setup workbook, whose first passwords are
always generated.
"""
import secrets
from datetime import date, datetime, timezone

from fastapi import APIRouter, Body, Depends, File, Form, Request, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, contains_eager, joinedload

from app.api.school_scope import admin_school
from app.core.errors import api_error
from app.core.rate_limit import limiter
from app.core.security import hash_first_password
from app.database import get_db
from app.dependencies import get_current_teacher, require_roles
from app.models import ClassLevel, School, SchoolAdmin, SignInFailure, Student, Teacher, User
from app.models.teacher_assignment import TeacherSectionAssignment
from app.services import code_prefix, teacher_assignment_service
from app.services.audit_service import log_audit_event
from app.services.auth_service import (
    address_locked_user_ids,
    clear_all_sign_in_locks,
    is_account_locked,
    is_locked_anywhere,
    lockout_minutes_for_role,
    unlock_account,
)
from app.services.session_service import revoke_all_sessions_for_user
from app.services.two_factor_service import clear_two_factor, verify_own_second_factor

router = APIRouter(prefix="/api/roster", tags=["roster"])

CREATABLE_ROLES = {"ADMIN", "TEACHER", "STUDENT"}

# A14 remainder (1 Oct 2026, email enumeration): User.email is unique across
# the WHOLE platform, and this used to answer "A user with email
# x@y.com already exists." -- so any school ADMIN (the everyday caller here)
# could confirm whether an arbitrary address was registered anywhere on the
# platform: another school's teacher, a student, another school's admin, the
# super admin. The rejection is now one fixed message, identical whoever
# the address belongs to (this school, another school, any role), that
# never echoes the address and never says it exists -- while still telling a
# legitimate admin what to do next. Nothing logs the address either: the
# audit row for a rejection (roster.person_create_email_rejected) records
# only role/school/count -- audit rows reach a user through their own
# /me/export, so the address must not be in them.
#
# What this deliberately can't hide: with platform-wide unique emails and
# synchronous creation, "created" vs "not created" is itself an answer.
# The rejection no longer says WHY or for WHOM, and each "free" probe leaves
# a real account in the school's roster plus an audit row, so it is noisy;
# closing it entirely would need a design change (per-school email
# uniqueness, or invite-and-verify account creation).
EMAIL_NOT_ACCEPTED_MESSAGE = (
    "This account could not be created with that email address. Check that it is typed correctly; "
    "if it is, use a different email address, or for a teacher or student leave the email blank "
    "(they can sign in with their login code instead)."
)


ACCOUNT_NOT_FOUND = "That account couldn't be found."


class _EmailNotAccepted(ValueError):
    """The email is already taken somewhere on the platform. A ValueError
    like every other _create_person rejection (same 422 shape to the
    client); a separate class only so the audit trail can count these."""

# A1 fix: a short, easy-to-transcribe-by-hand random password -- unambiguous
# character set (no 0/O/1/l/I) since this is read off a screen and typed by
# an adult on behalf of a student/teacher, or handed to a new admin
# verbally/in writing. 12 characters from a ~29-character alphabet is far
# outside guessing range while still being something a person can type
# without a password manager.
_INITIAL_PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _generate_initial_password(full_name: str) -> str:
    # full_name is unused now (kept as a parameter so call sites don't need
    # to change) -- the password is fully random and no longer derived from
    # the name at all, closing the "computable from a public name" gap A1
    # found.
    return "".join(secrets.choice(_INITIAL_PASSWORD_ALPHABET) for _ in range(12))


def _next_code(db: Session, model, code_column, tag: str, school: School) -> str:
    """STU-KICS-0001 style codes, with the school's stored prefix (#274,
    4 Dec 2026; services/code_prefix.py). Not a DB sequence: this counts the
    codes that begin the same way and retries forward on the rare
    collision -- fine at onboarding volume. The count is across every school
    on purpose: before prefixes were stored, Krama Demo School and Krama ICSE
    both issued STU-KRAM- codes, and a count of one school's alone would walk
    into the other's numbers."""
    stub = f"{tag}-{code_prefix.ensure_prefix(db, school)}-"
    seq = db.query(model).filter(code_column.like(f"{stub}%")).count() + 1
    for _ in range(200):
        candidate = f"{stub}{seq:04d}"
        if not db.query(model).filter(code_column == candidate).first():
            return candidate
        seq += 1
    api_error(500, "CODE_GENERATION_FAILED", "We couldn't generate an account code just now. Please try again.")


def _resolve_school(db: Session, user: User, requested_school_id: str | None) -> School:
    """The school this request acts on: school_scope.admin_school's rule,
    shared with every other admin route (A-022, 2 Dec 2026). Another
    school's id is the same 404 a made-up id gets."""
    return admin_school(db, user, requested_school_id)


def _create_person(
    db: Session,
    *,
    creator: User,
    school: School,
    role: str,
    full_name: str,
    email: str | None,
    class_name: str | None = None,
    section: str | None = None,
    designation: str | None = None,
    subject_specialization: str | None = None,
    qualification: str | None = None,
    chosen_code: str | None = None,
    class_level=None,
    prepared: tuple[str, str] | None = None,
    audit_details: dict | None = None,
) -> dict:
    """One new account with a generated first password (returned once).

    `prepared` (Phase 5 Batch 3): a first password and its hash made before
    the caller took the school lock (setup_import), so the slow hashing is
    not done while the school is locked. A first password belongs to no one
    in particular, so any prepared pair can serve any new person.

    `chosen_code` is a code the school typed in the setup workbook, already
    checked there (school_setup_service.make_plan); otherwise one is made.
    `class_level` likewise comes from the importer, which has checked it.

    A student's class and section are checked and stored the way the setup
    workbook stores them (A-023, 4 Dec 2026): the class as Krama's class
    code with its class level, the section trimmed and in capitals, 1 to 3
    letters. Before this a student saved here in section "a" was counted in
    5A on the setup screens but never matched by the assignment, tracker and
    report look-ups, which compare the section exactly."""
    full_name = (full_name or "").strip()
    if not full_name:
        raise ValueError("Full name is required.")
    if role == "STUDENT":
        if class_level is None:  # the importer passes the class it already checked
            from app.services.school_setup_service import student_class_and_section

            class_level, section = student_class_and_section(db, class_name, section)
        class_name = class_level.code
    cleaned_email = email.strip().lower() if email else None
    if cleaned_email and ("@" not in cleaned_email or cleaned_email.startswith("@") or cleaned_email.endswith("@")):
        raise ValueError("Enter a valid email address.")
    if role == "ADMIN" and not cleaned_email:
        raise ValueError("An email address is required for an admin account. Admins sign in with their email.")
    if cleaned_email and db.query(User).filter(User.email == cleaned_email).first():
        # Never echo the address or say it exists -- see EMAIL_NOT_ACCEPTED_MESSAGE.
        raise _EmailNotAccepted(EMAIL_NOT_ACCEPTED_MESSAGE)

    # Worked out before anything is written (it only reads), so a chosen
    # password can be checked against it and a refused row creates nothing.
    code = None
    if role == "TEACHER":
        code = chosen_code or _next_code(db, Teacher, Teacher.teacher_code, "TCH", school)
    elif role == "STUDENT":
        code = chosen_code or _next_code(db, Student, Student.student_code, "STU", school)

    if prepared is not None:
        initial_password, initial_hash = prepared
    else:
        initial_password = _generate_initial_password(full_name)
        initial_hash = hash_first_password(initial_password)
    new_user = User(
        full_name=full_name,
        email=cleaned_email,
        password_hash=initial_hash,
        role=role,
        is_active=True,
        # A1 fix: set for every new account, whichever role and whoever
        # chose the password. Its owner replaces it at first sign-in, and
        # can do nothing else until they have (dependencies.py).
        must_change_password=True,
    )
    db.add(new_user)
    db.flush()  # populate new_user.id

    if role == "ADMIN":
        db.add(SchoolAdmin(user_id=new_user.id, school_id=school.id))
    elif role == "TEACHER":
        db.add(
            Teacher(
                user_id=new_user.id,
                school_id=school.id,
                teacher_code=code,
                designation=designation,
                subject_specialization=subject_specialization,
                qualification=qualification,
            )
        )
    elif role == "STUDENT":
        db.add(
            Student(
                user_id=new_user.id,
                school_id=school.id,
                student_code=code,
                class_name=class_name,
                section=section,
                class_level_id=class_level.id,
            )
        )

    log_audit_event(
        db,
        "roster.person_created",
        user_id=creator.id,
        details={"createdUserId": new_user.id, "role": role, "schoolId": school.id, "code": code, **(audit_details or {})},
    )

    return {
        "id": new_user.id,
        "role": role,
        "fullName": new_user.full_name,
        "email": new_user.email,
        "code": code,
        "schoolId": school.id,
        "schoolName": school.name,
        "initialPassword": initial_password,
        "isActive": True,
        # A student's place, as the People list gives it: the Add card names
        # the section whose practice was added (#291).
        **({"className": class_name, "section": section} if role == "STUDENT" else {}),
    }


def own_code_if_super_admin(db: Session, user: User, request: Request, own_code: str | None, *, failed_event: str) -> None:
    """R4-2 (Phase 4 re-audit), widened by Shailesh on 11 Dec 2026: a Super
    Admin's session alone never issues a working password. Every door that
    hands one out -- Reset Password, Add a person, Add School, the School
    Setup import, New Slips, and Edit's code change -- asks a Super Admin
    for their own code (authenticator or backup) in the same request, as
    Reset Two-Factor does. A session left open, or taken, is then not
    enough to walk into a School Admin's or a teacher's account, and a
    teacher reads their students' uploaded work. School Admins acting in
    their own school are unchanged.

    Call it BEFORE anything is written: a wrong code is counted by
    record_failed_attempt, which commits, and would commit a half-done
    change with it. A right code commits nothing itself, so a refusal
    further on rolls its spend back too."""
    if user.role == "SUPER_ADMIN":
        verify_own_second_factor(db, user, request, own_code, failed_event=failed_event)


class PersonCreateRequest(BaseModel):
    role: str
    fullName: str
    email: str | None = None
    schoolId: str | None = None
    className: str | None = None
    section: str | None = None
    designation: str | None = None
    subjectSpecialization: str | None = None
    qualification: str | None = None
    # R4-2: a Super Admin's own code. Not the person's sign-in code.
    ownCode: str | None = None


@router.post("/people")
@limiter.limit("30/minute")
def create_person(
    request: Request,
    payload: PersonCreateRequest,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    role = payload.role.strip().upper()
    if role not in CREATABLE_ROLES:
        api_error(422, "VALIDATION_ERROR", "Choose whether this account is for an admin, a teacher or a student.")
    if role == "ADMIN" and user.role != "SUPER_ADMIN":
        api_error(403, "FORBIDDEN", "Only a Super Admin can create Admin accounts.")

    school = _resolve_school(db, user, payload.schoolId)
    own_code_if_super_admin(db, user, request, payload.ownCode, failed_event="roster.person_create_code_failed")
    # #291 (Phase 6 Batch 3a): a student added mid-year is given their
    # section's practice still due, by the move rule's own test. Under the
    # school lock, as a section move and the import are, and worked out
    # BEFORE the child exists, so they never count in the whole-section test.
    # Taken after the own-code check, which commits a wrong code.
    # The first password is hashed BEFORE the lock (Phase 5 Batch 3: the lock
    # holds every new row in the school), and handed in as `prepared`.
    level = section = None
    open_sets = None
    prepared = None
    if role == "STUDENT":
        from app.services import person_edit_service
        from app.services.school_setup_service import student_class_and_section
        from app.services.teacher_assignment_service import today_in_india

        if not (payload.fullName or "").strip():
            api_error(422, "VALIDATION_ERROR", "Full name is required.")
        try:
            level, section = student_class_and_section(db, payload.className, payload.section)
        except ValueError as exc:
            api_error(422, "VALIDATION_ERROR", str(exc))
        first_password = _generate_initial_password("")
        prepared = (first_password, hash_first_password(first_password))
        db.query(School.id).filter(School.id == school.id).with_for_update().one()
        open_sets = person_edit_service.open_whole_section_sets(db, school.id, level, section, today_in_india())
    try:
        result = _create_person(
            db,
            creator=user,
            school=school,
            role=role,
            full_name=payload.fullName,
            email=payload.email,
            class_name=payload.className,
            section=section if role == "STUDENT" else payload.section,
            designation=payload.designation,
            subject_specialization=payload.subjectSpecialization,
            qualification=payload.qualification,
            class_level=level,
            prepared=prepared,
            audit_details={"practiceAdded": len(open_sets)} if open_sets is not None else None,
        )
    except _EmailNotAccepted:
        db.rollback()
        # Recorded (without the address) so repeated rejections from one
        # account -- the signature of someone probing for registered
        # emails -- are visible to the platform operator afterwards.
        log_audit_event(
            db,
            "roster.person_create_email_rejected",
            user_id=user.id,
            request=request,
            details={"role": role, "schoolId": school.id, "count": 1},
        )
        db.commit()
        api_error(422, "VALIDATION_ERROR", EMAIL_NOT_ACCEPTED_MESSAGE)
    except ValueError as exc:
        db.rollback()
        api_error(422, "VALIDATION_ERROR", str(exc))

    if open_sets is not None:
        from app.services import person_edit_service

        db.flush()  # the session does not autoflush: the new Student row is written first
        student = db.query(Student).filter(Student.user_id == result["id"]).one()
        result["practiceAdded"] = person_edit_service.give_open_section_practice(db, student, open_sets)
    db.commit()
    return result


@router.get("/people")
def list_people(
    schoolId: str | None = None,
    role: str | None = None,
    search: str | None = None,
    includeInactive: bool = False,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    role_filter = role.strip().upper() if role else None
    if role_filter and role_filter not in CREATABLE_ROLES:
        api_error(422, "VALIDATION_ERROR", "Choose whether this account is for an admin, a teacher or a student.")

    # ADMIN is always pinned to their own school. SUPER_ADMIN without a
    # schoolId sees only the platform-wide ADMIN roster (there's no single
    # "their own school" to default to); passing schoolId scopes further
    # into that school's Admin/Teacher/Student list, same as Curriculum Studio.
    school = None
    if user.role == "SUPER_ADMIN" and not schoolId and role_filter != "ADMIN" and role_filter is not None:
        api_error(422, "VALIDATION_ERROR", "Choose a school to see its teachers and students.")
    if not (user.role == "SUPER_ADMIN" and not schoolId):
        school = _resolve_school(db, user, schoolId)

    search_term = f"%{search.strip().lower()}%" if search and search.strip() else None
    people: list[dict] = []
    # Accounts some address is locked out of (R3-1), read once for the list.
    address_locked = address_locked_user_ids(db)

    def _matches(*values: str | None) -> bool:
        if not search_term:
            return True
        return any(v and search_term.strip("%") in v.lower() for v in values)

    if role_filter in (None, "ADMIN"):
        # The account row is read in the same query (contains_eager), and
        # the school with it. Each used to be fetched on its own, one more
        # query per person -- about 1,500 for a school of 1,500, on a list
        # the dashboard now reads too (3 Oct 2026).
        q = (
            db.query(SchoolAdmin)
            .join(User, SchoolAdmin.user_id == User.id)
            .options(contains_eager(SchoolAdmin.user), joinedload(SchoolAdmin.school))
        )
        if school is not None:
            q = q.filter(SchoolAdmin.school_id == school.id)
        if not includeInactive:
            q = q.filter(SchoolAdmin.is_active.is_(True))
        for admin in q.all():
            if _matches(admin.user.full_name, admin.user.email):
                people.append(
                    {
                        "id": admin.user.id,
                        "role": "ADMIN",
                        "fullName": admin.user.full_name,
                        "email": admin.user.email,
                        "code": None,
                        "schoolId": admin.school_id,
                        "schoolName": admin.school.name if admin.school else None,
                        "isActive": admin.is_active and admin.user.is_active,
                        "isLocked": is_account_locked(admin.user) or admin.user.id in address_locked,
                        # NEW-P3-1: Reset Two-Factor is offered only where
                        # there is two-factor to reset.
                        "twoFactor": bool(admin.user.totp_enabled),
                        "_fresh": bool(admin.user.must_change_password) and admin.user.last_active_at is None,
                        "createdAt": admin.created_at.isoformat() if admin.created_at else None,
                    }
                )

    if school is not None and role_filter in (None, "TEACHER"):
        q = (
            db.query(Teacher)
            .join(User, Teacher.user_id == User.id)
            .options(contains_eager(Teacher.user))
            .filter(Teacher.school_id == school.id)
        )
        if not includeInactive:
            q = q.filter(Teacher.is_active.is_(True))
        for teacher in q.all():
            if _matches(teacher.user.full_name, teacher.user.email, teacher.teacher_code):
                people.append(
                    {
                        "id": teacher.user.id,
                        "role": "TEACHER",
                        "fullName": teacher.user.full_name,
                        "email": teacher.user.email,
                        "code": teacher.teacher_code,
                        "designation": teacher.designation,
                        # #290: shown in Edit Teacher, where it can be corrected.
                        "mobile": teacher.user.phone,
                        "schoolId": teacher.school_id,
                        "schoolName": school.name,
                        "isActive": teacher.is_active and teacher.user.is_active,
                        "isLocked": is_account_locked(teacher.user) or teacher.user.id in address_locked,
                        "_fresh": bool(teacher.user.must_change_password) and teacher.user.last_active_at is None,
                    }
                )

    if school is not None and role_filter in (None, "STUDENT"):
        q = (
            db.query(Student)
            .join(User, Student.user_id == User.id)
            .options(contains_eager(Student.user))
            .filter(Student.school_id == school.id)
        )
        if not includeInactive:
            q = q.filter(Student.is_active.is_(True))
        for student in q.all():
            if _matches(student.user.full_name, student.user.email, student.student_code):
                people.append(
                    {
                        "id": student.user.id,
                        "role": "STUDENT",
                        "fullName": student.user.full_name,
                        "email": student.user.email,
                        "code": student.student_code,
                        "className": student.class_name,
                        "section": student.section,
                        "rollNumber": student.roll_number,
                        "schoolId": student.school_id,
                        "schoolName": school.name,
                        "isActive": student.is_active and student.user.is_active,
                        "isLocked": is_account_locked(student.user) or student.user.id in address_locked,
                        "_fresh": bool(student.user.must_change_password) and student.user.last_active_at is None,
                    }
                )

    # Who has never signed in, for Edit's code field (NEW-P3-5): the account
    # rows are already loaded with each person, and the sessions are read in
    # one query for the whole list, not one per person.
    with_sessions = _signed_in_user_ids(db, [p["id"] for p in people])
    for p in people:
        p["neverSignedIn"] = p.pop("_fresh") and p["id"] not in with_sessions

    people.sort(key=lambda p: (p["role"], p["fullName"].lower()))
    return {"people": people}


def _manageable_account(
    db: Session,
    user: User,
    person_user_id: str,
    *,
    own_account_message: str,
    admin_account_message: str,
    super_admin_may_act_on_super_admin: bool = False,
) -> tuple[User, SchoolAdmin | Teacher | Student | None]:
    """The account `user` is asking to manage, and its role profile -- or an
    error if it isn't theirs to manage.

    One rule for every action an admin can take on someone else's account
    (activate/deactivate, reset password), so the two can never drift apart:
      * never your own account -- each action has a self-service equivalent
        or none at all, and its message says which;
      * never a Super Admin's;
      * an Admin's only by a Super Admin;
      * a Teacher's or Student's by a Super Admin, or by an Admin of the
        SAME school. The school comes from the admin's own SchoolAdmin row,
        looked up server-side (_resolve_school), never from the request.

    Since A-022 (2 Dec 2026) an account in another school, of any role,
    gets the 404 a made-up id gets, so an admin can't learn that an id is
    real by asking about it.

    This is the block update_person_status carried inline until 3 Oct 2026,
    moved here unchanged when reset_person_password needed the same answer.
    """
    target = db.get(User, person_user_id)
    if not target:
        api_error(404, "NOT_FOUND", ACCOUNT_NOT_FOUND)
    if target.id == user.id:
        api_error(422, "VALIDATION_ERROR", own_account_message)

    if target.role == "SUPER_ADMIN":
        # A school admin asking about a Super Admin's id is told what a
        # made-up id is told (NEW-G6-2, R3, 4 Dec 2026): nobody below a Super
        # Admin can act on one, so a different answer only confirms the id.
        if user.role != "SUPER_ADMIN":
            api_error(404, "NOT_FOUND", ACCOUNT_NOT_FOUND)
        # One action is allowed between Super Admins: Unlock (R3-1, 4 Dec
        # 2026). Until then nobody could open a locked Super Admin; only
        # waiting would, and someone repeating five wrong passwords does
        # not wait. A Super Admin is never managed from here otherwise.
        if not super_admin_may_act_on_super_admin:
            api_error(403, "FORBIDDEN", "Super Admin accounts can't be managed from this page.")
        return target, None
    elif target.role == "ADMIN":
        profile = db.query(SchoolAdmin).filter(SchoolAdmin.user_id == target.id).first()
        if user.role != "SUPER_ADMIN":
            # A-022: another school's admin reads exactly like a made-up id.
            # A fellow admin of the caller's own school is a real colleague
            # the caller can already see, so they keep the plain refusal.
            if not profile or profile.school_id != _resolve_school(db, user, None).id:
                api_error(404, "NOT_FOUND", ACCOUNT_NOT_FOUND)
            api_error(403, "FORBIDDEN", admin_account_message)
    elif target.role == "TEACHER":
        profile = db.query(Teacher).filter(Teacher.user_id == target.id).first()
        if user.role == "ADMIN" and (not profile or profile.school_id != _resolve_school(db, user, None).id):
            api_error(404, "NOT_FOUND", ACCOUNT_NOT_FOUND)
    elif target.role == "STUDENT":
        profile = db.query(Student).filter(Student.user_id == target.id).first()
        if user.role == "ADMIN" and (not profile or profile.school_id != _resolve_school(db, user, None).id):
            api_error(404, "NOT_FOUND", ACCOUNT_NOT_FOUND)
    else:
        api_error(422, "VALIDATION_ERROR", "This type of account can't be managed from this page.")
    return target, profile


class StatusUpdateRequest(BaseModel):
    isActive: bool
    # #273: the ids of the classes the admin was shown and agreed to end,
    # when deactivating a teacher who still teaches. Ignored otherwise.
    endSections: list[str] | None = None


def _holds_sections_refusal(sections: list[dict], name: str):
    count = len(sections)
    api_error(
        409,
        "TEACHER_HOLDS_SECTIONS",
        f"{name} still teaches {count} class{'es' if count != 1 else ''}. Deactivating them ends "
        f"{'those classes' if count != 1 else 'that class'} today, and each is left with no teacher until you "
        "assign one.",
        details={"sections": sections},
    )


@router.patch("/people/{person_user_id}/status")
def update_person_status(
    person_user_id: str,
    payload: StatusUpdateRequest,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    target, profile = _manageable_account(
        db,
        user,
        person_user_id,
        own_account_message="You can't deactivate or reactivate your own account.",
        admin_account_message="Only a Super Admin can change an Admin account's status.",
    )

    ended: list[dict] = []
    if not payload.isActive and target.role == "TEACHER" and profile is not None:
        # #273: a teacher's classes end with the deactivation, after the
        # admin has seen them, or the sections stay frozen behind an account
        # that can't sign in. The school's row is held until the commit so a
        # class can't be given to this teacher in between. This also tidies a
        # teacher deactivated before this rule who still holds classes.
        teacher_assignment_service.lock_school_assignments(db, profile.school_id)
        sections = teacher_assignment_service.open_sections_for_teacher(db, profile)
        if sections:
            if payload.endSections is None:
                _holds_sections_refusal(sections, target.full_name)
            try:
                rows = teacher_assignment_service.end_assignments_for_teacher(
                    db, teacher=profile, assignment_ids=set(payload.endSections)
                )
            except teacher_assignment_service.OpenSectionsChanged:
                _holds_sections_refusal(sections, target.full_name)
            ended = sorted(
                ({"id": r.id, "label": teacher_assignment_service.section_label(r)} for r in rows),
                key=lambda s: s["label"],
            )

    target.is_active = payload.isActive
    if profile is not None:
        profile.is_active = payload.isActive
    if not payload.isActive:
        # Force-logout any active session immediately, same mechanism the
        # User model already documents for admin-triggered logout. The rows
        # end too, as every other way of ending all sessions does (#10): a
        # token renewed by a request already in flight would otherwise carry
        # a later iat and work again once the person is reactivated.
        target.session_invalidated_at = datetime.now(timezone.utc)
        revoke_all_sessions_for_user(db, target.id)

    log_audit_event(
        db,
        "roster.person_status_changed",
        user_id=user.id,
        request=request,
        details={
            "targetUserId": target.id,
            "role": target.role,
            "isActive": payload.isActive,
            **({"endedSections": ended} if ended else {}),
        },
    )
    db.commit()
    return {"id": target.id, "isActive": target.is_active, "endedSections": [s["label"] for s in ended]}


class ResetPasswordRequest(BaseModel):
    # R4-2: a Super Admin's own code. A School Admin sends no body at all.
    ownCode: str | None = None


@router.post("/people/{person_user_id}/reset-password")
@limiter.limit("30/minute")
def reset_person_password(
    person_user_id: str,
    request: Request,
    response: Response,
    payload: ResetPasswordRequest | None = Body(default=None),
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """An admin resets someone else's forgotten password (3 Oct 2026).

    The gap this closes. A signed-in person can change their own password
    (POST /auth/change-password), but someone who has FORGOTTEN it cannot
    sign in to do that, and until now nothing in the product could help
    them: the only reset was scripts/reset_test_account_password.py, run by
    the platform operator against the database. Meanwhile the sign-in page
    told them "Your school coordinator can reset it for you" -- a promise
    with nothing behind it.

    The intended flow, in Shailesh's words: teachers and students change
    their own password day to day, "and fall back to admin in cases of any
    issues". This is that fallback. Self-service "forgot password" by email
    is not possible yet -- the platform sends no email (config.py: SMTP was
    deliberately left out), and a teacher or student account does not need
    an email address at all.

    What it does:
      * Sets a new random password, the same kind account creation issues
        (_generate_initial_password): unguessable, and typeable by hand.
        The admin does not choose it: for a reset there is nothing to gain
        from a chosen one, and a random one cannot be guessed or reused.
      * Returns it ONCE, in this response. It is stored only as a hash;
        nothing can show it again. If it is lost before it is handed over,
        reset again.
      * Sets must_change_password, so the temporary password is replaced by
        one only its owner knows. Enforced server-side for every role
        (dependencies.py, MUST_CHANGE_PASSWORD_ROLES): until they choose
        their own, the account can do nothing else.
      * Signs the person out everywhere. password_changed_at rejects every
        token issued before this second (dependencies.py compares in whole
        seconds), and revoking their session rows catches one issued within
        it -- and keeps the "signed-in devices" list true. If the reset was
        needed because someone else knew the old password, that someone is
        out too.
      * Clears a sign-in lockout. Forgetting a password and getting locked
        out for guessing are the same afternoon; the new password should
        work the moment it is handed over.

    What it deliberately leaves alone: two-factor. A Super Admin resetting
    an Admin's password does not touch that admin's authenticator or backup
    codes -- the second factor is not something this action has any reason
    to weaken. A lost authenticator is Reset Two-Factor's job (below, since
    NEW-P3-1), which also issues a temporary password.

    Who may call it is _manageable_account's rule, the same one
    activate/deactivate uses.
    """
    target, profile = _manageable_account(
        db,
        user,
        person_user_id,
        own_account_message="You can't reset your own password here. Use Change Password in your profile menu.",
        admin_account_message="Only a Super Admin can reset an Admin's password.",
    )
    if not target.is_active:
        # A temporary password for an account that cannot sign in would be
        # handed over, tried, and fail with a message about something else.
        api_error(409, "ACCOUNT_INACTIVE", "This account is inactive. Reactivate it before resetting its password.")
    own_code_if_super_admin(
        db, user, request, payload.ownCode if payload else None, failed_event="roster.password_reset_code_failed"
    )

    temporary_password = _generate_initial_password(target.full_name)
    target.password_hash = hash_first_password(temporary_password)
    target.must_change_password = True
    target.password_changed_at = datetime.now(timezone.utc)
    clear_all_sign_in_locks(db, target)
    revoke_all_sessions_for_user(db, target.id)

    # Two rows, neither containing the password. One on the admin's trail
    # (who did it, to whom); one on the account owner's, because a reset is
    # a security event on THEIR account and audit rows are what a person
    # sees in their own data export -- it names the role that did it, not
    # the individual.
    log_audit_event(
        db,
        "roster.person_password_reset",
        user_id=user.id,
        request=request,
        details={"targetUserId": target.id, "role": target.role},
    )
    log_audit_event(
        db,
        "auth.password_reset_by_admin",
        user_id=target.id,
        details={"byRole": user.role},
    )
    db.commit()

    # The identifier the person signs in with, so the admin can hand over
    # both halves together: a code for students and teachers (who may have
    # no email), the email for admins (who have no code).
    sign_in_with = target.email
    if target.role == "STUDENT" and profile is not None:
        sign_in_with = profile.student_code
    elif target.role == "TEACHER" and profile is not None:
        sign_in_with = profile.teacher_code

    # A response that carries a password must not be written to any cache.
    response.headers["Cache-Control"] = "no-store"
    return {
        "id": target.id,
        "fullName": target.full_name,
        "role": target.role,
        "signInWith": sign_in_with,
        "temporaryPassword": temporary_password,
        "mustChangePassword": True,
    }


# --- Resetting a School Admin's two-factor (NEW-P3-1, Phase 4 Batch 6, 10 Dec 2026) ---------
# The way back in for a School Admin who has lost their phone and their
# backup codes. Two-factor is mandatory for admins and can't be turned off,
# so until now that admin was out for good. (With a backup code left, they
# sign in and use Move To A New Phone on their own Security page instead.)
#
# Shailesh, 10 Dec 2026 ("go with the most suited and the best option"):
#   * Only a Super Admin, only for a School Admin. A Super Admin's own
#     two-factor is reset on the server (scripts/reset_two_factor.py).
#   * The Super Admin proves their OWN second factor first. A Super Admin's
#     session alone -- left open, or stolen -- must not be enough to take
#     over a school's admin account.
#   * It also issues a temporary password, exactly as Reset Password does.
#     Without that, anyone who knew the admin's password could sign in after
#     the reset and set up two-factor on a phone of their own before the
#     real admin did. With it, the admin's next sign-in is a new admin's:
#     the temporary password, their own password, then two-factor.

TWO_FACTOR_RESET_SUPER_ADMIN_ONLY = "Only a Super Admin can reset an admin's two-factor."


class ResetTwoFactorRequest(BaseModel):
    code: str | None = None


@router.post("/people/{person_user_id}/reset-two-factor")
@limiter.limit("10/minute")
def reset_person_two_factor(
    person_user_id: str,
    request: Request,
    response: Response,
    payload: ResetTwoFactorRequest,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    if user.role != "SUPER_ADMIN":
        # Refused before the target is looked at, so it says nothing about it.
        api_error(403, "FORBIDDEN", TWO_FACTOR_RESET_SUPER_ADMIN_ONLY)
    target, _profile = _manageable_account(
        db,
        user,
        person_user_id,
        own_account_message=(
            "You can't reset your own two-factor here. For a new phone, use Move To A New Phone on your "
            "Security page."
        ),
        admin_account_message=TWO_FACTOR_RESET_SUPER_ADMIN_ONLY,
    )
    if target.role != "ADMIN":
        api_error(
            422,
            "VALIDATION_ERROR",
            "Teachers and students don't use two-factor, so there is nothing to reset. To help them sign in, "
            "use Reset Password.",
        )
    if not target.is_active:
        api_error(409, "ACCOUNT_INACTIVE", "This account is inactive. Reactivate it before resetting its two-factor.")
    if not target.totp_enabled:
        api_error(
            409,
            "NOT_ENABLED",
            f"{target.full_name} hasn't set up two-factor yet, so there is nothing to reset. They set it up "
            "the next time they sign in.",
        )
    # The Super Admin's own code, checked last so a refusal above never
    # spends it. A wrong one counts toward the Super Admin's own lock.
    verify_own_second_factor(db, user, request, payload.code, failed_event="roster.two_factor_reset_code_failed")

    temporary_password = _generate_initial_password(target.full_name)
    target.password_hash = hash_first_password(temporary_password)
    target.must_change_password = True
    target.password_changed_at = datetime.now(timezone.utc)
    clear_two_factor(target)
    clear_all_sign_in_locks(db, target)
    revoke_all_sessions_for_user(db, target.id)

    # Two rows, as Reset Password writes, neither holding a secret: the Super
    # Admin's (who did it, to whom) and the admin's own (a security event on
    # their account, naming the role that did it).
    log_audit_event(
        db,
        "roster.person_two_factor_reset",
        user_id=user.id,
        request=request,
        details={"targetUserId": target.id, "role": target.role, "passwordReset": True},
    )
    log_audit_event(
        db,
        "auth.two_factor_reset_by_admin",
        user_id=target.id,
        details={"byRole": user.role, "passwordReset": True},
    )
    db.commit()

    response.headers["Cache-Control"] = "no-store"
    return {
        "id": target.id,
        "fullName": target.full_name,
        "role": target.role,
        "signInWith": target.email,
        "temporaryPassword": temporary_password,
        "mustChangePassword": True,
        "twoFactorReset": True,
    }


# --- Unlocking a locked sign-in (A-021, 1 Dec 2026) ------------------------------------------
# Five wrong passwords lock an account (services/auth_service.py: a student
# for 2 minutes, a teacher for 5, admins for 15). Sign-in codes run in order
# within a school, so a child who types a classmate's code -- or the
# teacher's -- can lock that person out at the start of a lesson. Until now
# the only way to open the account sooner was a password reset, which also
# hands out a new password. Unlock opens it and changes nothing else.
#
# Who may (Shailesh, 1 Dec 2026): a teacher for their own current students;
# a school admin for their own school's teachers and students (a Super Admin
# for anyone, admins included) -- the same rule as activate and reset,
# _manageable_account. An account that is not locked is left exactly as it
# is (auth_service.unlock_account).


@router.post("/people/{person_user_id}/unlock")
@limiter.limit("30/minute")
def unlock_person(
    person_user_id: str,
    request: Request,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    target, _profile = _manageable_account(
        db,
        user,
        person_user_id,
        own_account_message="You can't unlock your own account here.",
        admin_account_message="Only a Super Admin can unlock an Admin account.",
        super_admin_may_act_on_super_admin=True,
    )
    was_locked = unlock_account(db, target, actor=user, request=request)
    db.commit()
    return {"id": target.id, "wasLocked": was_locked, "isLocked": is_locked_anywhere(db, target)}


# --- Correcting a person (A-039, NEW-P3-5; Phase 4 Batch 2, 8 Dec 2026) ---------------------
# Until now nothing could change a name, class, section, roll number or code
# once a person was on Krama: a typo on the workbook stayed on every slip,
# list and report, and a child who changed section could only be imported
# again as a new child. Who may (P4-D4): _manageable_account's rule, so a
# School Admin for their own school's teachers and students, the Super Admin
# for anyone's, and a School Admin's name by the Super Admin only.

NAME_MAX = 150
CODE_SIGNED_IN = (
    "This person has already signed in, so their code can't be changed. They keep the code they sign in with."
)

# A teacher's email and mobile (#290, Phase 6 Batch 3b, 18 Dec 2026). Both
# sign a teacher in (auth_service matches lower(email) or phone) and are how
# the setup workbook recognises a teacher already on Krama, so a wrong one
# could not be put right until now. A School Admin's email stays the Super
# Admin's to change, elsewhere; a student's is not changed here.
EMAIL_MAX = 150  # users.email is String(150): longer is a DataError on Postgres
CONTACT_TEACHER_ONLY = "Only a teacher's email and mobile can be corrected here."
EMAIL_TOO_LONG = f"Keep the email to {EMAIL_MAX} characters."
# The workbook's own sentences (school_setup_service.make_plan).
EMAIL_SHAPE = "Email doesn't look like an email address."
MOBILE_SHAPE = "Mobile must be a 10-digit Indian mobile number."
EDIT_NOT_SAVED = "{name}'s details couldn't be saved just now. Open them again, check them and save."

_KEEP = object()  # a contact field that was left out, or typed as it already is

# An edit costs a prober less than a create (nothing is left behind), so an
# admin whose typed emails or mobiles were refused this many times in an hour
# changes none for the rest of that hour (#290).
CONTACT_REFUSALS_PER_HOUR = 5


def _contact_changes_paused(db: Session, user: User) -> int:
    """Whole minutes until this admin may change a teacher's email or mobile
    again, or 0. Counted from their own refusal rows, read and compared in
    Python as UTC (SQLite hands the time back without its zone)."""
    from datetime import timedelta

    from app.models import AuditLog

    now = datetime.now(timezone.utc)
    hour_ago = now - timedelta(hours=1)
    recent = []
    for (at,) in (
        db.query(AuditLog.created_at)
        .filter(AuditLog.user_id == user.id, AuditLog.event_type == "roster.person_edit_contact_rejected")
        .order_by(AuditLog.created_at.desc())
        .limit(CONTACT_REFUSALS_PER_HOUR)
    ):
        if at is None:
            continue
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        if at > hour_ago:
            recent.append(at)
    if len(recent) < CONTACT_REFUSALS_PER_HOUR:
        return 0
    # The pause ends when the oldest of these is an hour old.
    seconds = (min(recent) + timedelta(hours=1) - now).total_seconds()
    return max(1, -(-int(seconds) // 60))


def _paused_sentence(minutes: int) -> str:
    wait = "a minute" if minutes == 1 else f"{minutes} minutes"
    return (
        f"{CONTACT_REFUSALS_PER_HOUR} emails or mobiles you typed were refused in the last hour, so a teacher's "
        f"email and mobile can't be changed for {wait}. Check the details with the teacher before trying again."
    )


def _mask_email(email: str | None) -> str | None:
    """n***@abcschool.in: enough for the trail to show which address it was
    without holding it (audit rows reach people through their data export)."""
    if not email:
        return None
    local, _at, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


def _mask_mobile(mobile: str | None) -> str | None:
    """******3210."""
    if not mobile:
        return None
    return "*" * max(len(mobile) - 4, 0) + mobile[-4:]


def _typed_email(text: str, current: str | None):
    """The email typed for a teacher, trimmed and in small letters; None to
    clear it; _KEEP when it is the one they have. Refuses a bad one with the
    workbook's sentence."""
    typed = text.strip().lower()
    if len(typed) > EMAIL_MAX:
        api_error(422, "VALIDATION_ERROR", EMAIL_TOO_LONG)
    if typed and ("@" not in typed or typed.startswith("@") or typed.endswith("@") or any(c.isspace() for c in typed)):
        api_error(422, "VALIDATION_ERROR", EMAIL_SHAPE)
    typed = typed or None
    return _KEEP if typed == ((current or "").strip().lower() or None) else typed


def _typed_mobile(text: str, current: str | None):
    """The mobile typed, as the workbook stores one (10 digits, no +91);
    None to clear it; _KEEP when it is the one they have."""
    from app.services.school_setup_service import normal_mobile

    raw = text.strip()
    typed = normal_mobile(raw) if raw else None
    if raw and not typed:
        api_error(422, "VALIDATION_ERROR", MOBILE_SHAPE)
    have = (normal_mobile(current) or current) if current else None
    return _KEEP if typed == have else typed


def _contact_taken(db: Session, target_id: str, email, mobile) -> str | None:
    """Which typed contact belongs to anyone else on Krama, any school, any
    role: "email", "mobile" or None. Emails compared in small letters, as
    sign-in compares them."""
    if email not in (_KEEP, None) and (
        db.query(User.id).filter(func.lower(User.email) == email, User.id != target_id).first() is not None
    ):
        return "email"
    if mobile not in (_KEEP, None) and (
        db.query(User.id).filter(User.phone == mobile, User.id != target_id).first() is not None
    ):
        return "mobile"
    return None


def _refuse_contact(db: Session, user: User, request: Request, *, field: str, role: str, school_id: str | None):
    """The same sentence whoever holds the address or number (this school or
    another, a teacher, a student or an admin), as the workbook says it, so
    the dialog can't be used to find out who is on Krama. The refusal is
    recorded without the address, as roster.person_create_email_rejected
    is: an edit costs a prober less than a create (nothing is left behind),
    so this row is the only trace of one."""
    from app.services.school_setup_service import EMAIL_NOT_ACCEPTED, MOBILE_NOT_ACCEPTED

    db.rollback()
    log_audit_event(
        db,
        "roster.person_edit_contact_rejected",
        user_id=user.id,
        request=request,
        details={"role": role, "schoolId": school_id, "field": field, "count": 1},
    )
    db.commit()
    api_error(422, "VALIDATION_ERROR", EMAIL_NOT_ACCEPTED if field == "email" else MOBILE_NOT_ACCEPTED)


class PersonEditRequest(BaseModel):
    fullName: str | None = None
    className: str | None = None
    section: str | None = None
    # "" clears the roll number; leaving it out keeps it (and a section
    # change carries it over, checked in the new section).
    rollNumber: str | None = None
    code: str | None = None
    # #290: a teacher's email and mobile. "" clears one; leaving it out keeps it.
    email: str | None = None
    mobile: str | None = None
    # R4-2: a Super Admin's own code, asked only when a new sign-in code
    # (and so a new first password) is issued. Not `code`, the sign-in code.
    ownCode: str | None = None


def never_signed_in(db: Session, user: User) -> bool:
    """Has this person never signed in? The test People's and the school
    page's "Signed In" column uses (a first password never replaced and no
    activity), and no sign-in session on record either: a sign-in writes a
    session row before the first request records activity."""
    from app.models import UserSession

    if not user.must_change_password or user.last_active_at is not None:
        return False
    return db.query(UserSession.id).filter(UserSession.user_id == user.id).first() is None


def _signed_in_user_ids(db: Session, user_ids: list[str]) -> set[str]:
    """never_signed_in's opposite for a whole list, in one query per 500."""
    from app.models import UserSession

    seen: set[str] = set()
    for start in range(0, len(user_ids), 500):
        chunk = user_ids[start:start + 500]
        seen.update(uid for (uid,) in db.query(UserSession.user_id).filter(UserSession.user_id.in_(chunk)).distinct())
    return seen


def _person_row(db: Session, target: User, profile) -> dict:
    """One person as GET /roster/people lists them."""
    row = {
        "id": target.id,
        "role": target.role,
        "fullName": target.full_name,
        "email": target.email,
        "code": None,
        "schoolId": getattr(profile, "school_id", None),
        "isActive": target.is_active and bool(getattr(profile, "is_active", True)),
        "isLocked": is_locked_anywhere(db, target),
        "neverSignedIn": never_signed_in(db, target),
    }
    if target.role == "TEACHER" and profile is not None:
        row.update(code=profile.teacher_code, designation=profile.designation, mobile=target.phone)
    elif target.role == "STUDENT" and profile is not None:
        row.update(code=profile.student_code, className=profile.class_name, section=profile.section,
                   rollNumber=profile.roll_number)
    return row


def _clean_name(text: str) -> str:
    name = " ".join((text or "").split())
    if not name:
        api_error(422, "VALIDATION_ERROR", "Enter the person's full name.")
    if len(name) > NAME_MAX:
        api_error(422, "VALIDATION_ERROR", f"Keep the name to {NAME_MAX} characters.")
    return name


def _roll_holder(db: Session, student: Student, class_code: str, section: str, roll: str) -> str | None:
    """The name of another student of the school who has this roll number in
    that section ("07" and 7 are the same, as on the workbook), or None."""
    from app.services.school_setup_service import _roll_key

    wanted = _roll_key(roll)
    for other, person in (
        db.query(Student, User)
        .join(User, User.id == Student.user_id)
        .filter(
            Student.school_id == student.school_id,
            Student.id != student.id,
            func.trim(Student.class_name) == class_code,
            func.upper(func.trim(Student.section)) == section,
            Student.roll_number.isnot(None),
        )
    ):
        if _roll_key(other.roll_number) == wanted:
            return person.full_name
    return None


def _code_trouble(db: Session, school: School, target: User, code: str) -> str | None:
    """Why a typed code can't be this person's, said to their school's admin.
    The workbook's rules (#274): the school's own prefix, its shape, and not
    already someone's. A holder at this school is named (prefixes are unique,
    so a code of this school's shape can only clash here); anything else gets
    the same sentence whoever holds it."""
    from app.services.school_setup_service import _code_used_anywhere

    problem = code_prefix.code_problem(code, code_prefix.ensure_prefix(db, school), editing=True)
    if problem:
        return problem
    for model, column in ((Student, Student.student_code), (Teacher, Teacher.teacher_code)):
        holder = (
            db.query(User.full_name)
            .join(model, model.user_id == User.id)
            .filter(model.school_id == school.id, func.upper(column) == code, User.id != target.id)
            .first()
        )
        if holder is not None:
            return f"The code {code} already belongs to {holder[0]} at this school."
    if _code_used_anywhere(db, code):
        return "This code can't be used. Choose another."
    return None


@router.patch("/people/{person_user_id}")
@limiter.limit("30/minute")
def edit_person(
    person_user_id: str,
    payload: PersonEditRequest,
    request: Request,
    response: Response,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    from app.services import person_edit_service
    from app.services.school_setup_service import _ROLL, student_class_and_section

    target, profile = _manageable_account(
        db,
        user,
        person_user_id,
        own_account_message="You can't change your own details here.",
        admin_account_message="Only a Super Admin can correct a School Admin's details.",
    )
    if target.role != "TEACHER" and (payload.email is not None or payload.mobile is not None):
        api_error(422, "VALIDATION_ERROR", CONTACT_TEACHER_ONLY)
    if target.role == "ADMIN":
        if any(v is not None for v in (payload.className, payload.section, payload.rollNumber, payload.code)):
            api_error(422, "VALIDATION_ERROR", "Only a School Admin's name can be corrected here.")
    elif target.role == "TEACHER":
        if any(v is not None for v in (payload.className, payload.section, payload.rollNumber)):
            api_error(422, "VALIDATION_ERROR", "Only a student has a class, section and roll number.")
    school = db.get(School, profile.school_id) if profile is not None else None
    if school is not None:
        # One change to a school's people at a time, as the workbook import
        # does (roll numbers are kept unique by this check, not by the
        # database), and a code checked here can't be taken meanwhile.
        db.query(School.id).filter(School.id == school.id).with_for_update().one()
        # Read again under the lock: another change may have landed while we waited.
        db.refresh(target)
        if profile is not None:
            db.refresh(profile)

    changed: list[str] = []
    before: dict = {}
    after: dict = {}

    name = _clean_name(payload.fullName) if payload.fullName is not None else None
    if name is not None and name != target.full_name:
        changed.append("fullName")

    # Every check comes before anything is written: a refusal never leaves
    # half a change behind.
    new_code = None
    if payload.code is not None and target.role in ("TEACHER", "STUDENT"):
        typed_code = code_prefix.normalise_code(payload.code)
        current_code = profile.teacher_code if target.role == "TEACHER" else profile.student_code
        if not typed_code:
            api_error(422, "VALIDATION_ERROR", "Enter the code, or leave it as it is.")
        if typed_code != (current_code or "").upper():
            if not never_signed_in(db, target):
                api_error(409, "ALREADY_SIGNED_IN", CODE_SIGNED_IN)
            trouble = _code_trouble(db, school, target, typed_code)
            if trouble:
                api_error(422, "VALIDATION_ERROR", trouble)
            new_code = typed_code

    # #290: a teacher's email and mobile, checked by the workbook's rules,
    # and before the Super Admin's own code below so a refusal doesn't use
    # up a one-time code.
    new_email = new_mobile = _KEEP
    if target.role == "TEACHER":
        if payload.email is not None:
            new_email = _typed_email(payload.email, target.email)
        if payload.mobile is not None:
            new_mobile = _typed_mobile(payload.mobile, target.phone)
        # A new address or number is looked up only while this admin isn't
        # paused; a paused try looks nothing up and writes no row, so it
        # can't keep the pause going. Clearing one looks nothing up either.
        if new_email not in (_KEEP, None) or new_mobile not in (_KEEP, None):
            minutes = _contact_changes_paused(db, user)
            if minutes:
                api_error(429, "CONTACT_CHANGES_PAUSED", _paused_sentence(minutes))
        taken = _contact_taken(db, target.id, new_email, new_mobile)
        if taken:
            _refuse_contact(db, user, request, field=taken, role=target.role, school_id=getattr(profile, "school_id", None))
    contact_changed = new_email is not _KEEP or new_mobile is not _KEEP

    # No own code for a Super Admin correcting an email or mobile: nothing
    # is sent to either today (the platform sends no email or text). A
    # reset-by-email or by text would make this change hand over an account,
    # and then it needs one, as a new code does.
    if new_code is not None:
        # Before the student's move below, which writes (R4-2).
        own_code_if_super_admin(db, user, request, payload.ownCode, failed_event="roster.person_edit_code_failed")

    moved = None
    if target.role == "STUDENT":
        old_class, old_section, old_roll = profile.class_name, profile.section, profile.roll_number
        new_class, new_section = old_class, old_section
        level = None
        if payload.className is not None or payload.section is not None:
            try:
                level, new_section = student_class_and_section(
                    db,
                    payload.className if payload.className is not None else old_class,
                    payload.section if payload.section is not None else old_section,
                )
            except ValueError as exc:
                api_error(422, "VALIDATION_ERROR", str(exc))
            new_class = level.code
        new_roll = old_roll
        if payload.rollNumber is not None:
            typed = payload.rollNumber.strip()
            if typed and not _ROLL.match(typed):
                api_error(422, "VALIDATION_ERROR", "Roll Number can have letters, digits, / and - only, up to 20.")
            new_roll = typed or None
        section_moved = (new_class, new_section) != (old_class, old_section)
        if new_roll and (section_moved or new_roll != old_roll):
            holder = _roll_holder(db, profile, new_class, new_section, new_roll)
            if holder:
                api_error(422, "VALIDATION_ERROR", f"Roll number {new_roll} in {new_class}{new_section} already belongs to {holder}.")
        if new_class != old_class:
            changed.append("className")
        if new_section != old_section:
            changed.append("section")
        if new_roll != old_roll:
            changed.append("rollNumber")
        if section_moved or new_roll != old_roll:
            before.update(className=old_class, section=old_section, rollNumber=old_roll)
            after.update(className=new_class, section=new_section, rollNumber=new_roll)
        if section_moved:
            old_level = db.get(ClassLevel, profile.class_level_id) if profile.class_level_id else (
                db.query(ClassLevel).filter(ClassLevel.code == (old_class or "").strip()).first()
            )
            result = person_edit_service.move_open_work(
                db, profile, old_level=old_level, old_section=(old_section or "").strip().upper() or None,
                new_level=level, new_section=new_section,
            )
            moved = {
                "from": f"{old_class or ''}{old_section or ''}",
                "to": f"{new_class}{new_section}",
                "practiceRemoved": result.practice_removed,
                "practiceAdded": result.practice_added,
                "papersRemoved": result.papers_removed,
            }
            profile.class_name, profile.class_level_id, profile.section = new_class, level.id, new_section
        profile.roll_number = new_roll

    sign_in = None
    if new_code is not None:
        current_code = profile.teacher_code if target.role == "TEACHER" else profile.student_code
        if target.role == "TEACHER":
            profile.teacher_code = new_code
        else:
            profile.student_code = new_code
        changed.append("code")
        before["code"], after["code"] = current_code, new_code
        # The old slip is void, both halves: a new code and a new first
        # password, handed over once, as a reset does.
        password = _generate_initial_password(target.full_name)
        target.password_hash = hash_first_password(password)
        target.must_change_password = True
        target.password_changed_at = datetime.now(timezone.utc)
        clear_all_sign_in_locks(db, target)
        revoke_all_sessions_for_user(db, target.id)
        sign_in = {"signInWith": new_code, "temporaryPassword": password}

    if contact_changed:
        if new_email is not _KEEP:
            changed.append("email")
            before["email"], after["email"] = _mask_email(target.email), _mask_email(new_email)
            target.email = new_email
        if new_mobile is not _KEEP:
            changed.append("mobile")
            before["mobile"], after["mobile"] = _mask_mobile(target.phone), _mask_mobile(new_mobile)
            target.phone = new_mobile
        # What they sign in with changed, so every sign-in of theirs ends,
        # as an admin's reset does: the timestamp refuses every token issued
        # before this second, the rows refuse one issued within it.
        sessions_ended_at = datetime.now(timezone.utc)
        target.session_invalidated_at = sessions_ended_at
        revoke_all_sessions_for_user(db, target.id)

    # Read before a rollback, which expires them; the name as it is saved
    # now, not as typed.
    target_id, target_role, target_name = target.id, target.role, target.full_name
    school_id = getattr(profile, "school_id", None)

    if name is not None:
        target.full_name = name

    if changed:
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            # A unique index refused the row: an address, number or code
            # was given to someone else since the checks above (the school
            # lock doesn't hold another school's changes). Look again to
            # say which.
            taken = _contact_taken(db, target_id, new_email, new_mobile)
            if taken:
                _refuse_contact(db, user, request, field=taken, role=target_role, school_id=school_id)
            if new_code is not None:
                api_error(409, "CODE_TAKEN", "That code was just given to someone else. Choose another.")
            api_error(409, "EDIT_NOT_SAVED", EDIT_NOT_SAVED.format(name=target_name))
        details = {"targetUserId": target.id, "role": target.role, "changed": changed}
        if before:
            details.update({"from": before, "to": after})
        if moved:
            details.update(
                practiceRemoved=moved["practiceRemoved"], practiceAdded=moved["practiceAdded"],
                papersRemoved=moved["papersRemoved"],
            )
        # Two rows, as a reset leaves: who did it, to whom; and one on the
        # person's own trail, which reaches them in their data export. Never
        # a name: the trail says the name changed, not what it was.
        log_audit_event(db, "roster.person_edited", user_id=user.id, request=request, details=details)
        own = {"byRole": user.role, "changed": changed}
        if contact_changed:
            # The same instant as session_invalidated_at: how the teacher's
            # sign-out is told why (dependencies._all_sessions_ended_sentence).
            own["sessionsEndedAt"] = sessions_ended_at.isoformat()
        log_audit_event(db, "account.details_changed_by_admin", user_id=target.id, details=own)
    db.commit()
    db.refresh(target)
    if profile is not None:
        db.refresh(profile)
    if sign_in:
        response.headers["Cache-Control"] = "no-store"
    return {"person": _person_row(db, target, profile), "changed": changed, "moved": moved, "signIn": sign_in}


# What a teacher is told about a student who is not theirs to unlock -- the
# same answer, word for word, as for an id that does not exist, so the route
# confirms nothing about anyone outside the teacher's own sections.
_NOT_YOUR_STUDENT = "That student couldn't be found in your classes."


def _teachers_current_students(db: Session, teacher: Teacher):
    """The students of the teacher's current sections: the same matching the
    My Classes counts use (routes_overviews._students_in_section) -- class by
    level or by its code, section compared trimmed and upper-cased -- for
    every section the teacher holds today (no end date)."""
    sections = (
        db.query(TeacherSectionAssignment)
        .filter(TeacherSectionAssignment.teacher_id == teacher.id, TeacherSectionAssignment.end_date.is_(None))
        .all()
    )
    if not sections:
        return None
    matches = []
    for tsa in sections:
        level = tsa.class_level
        class_match = Student.class_level_id == tsa.class_level_id
        if level is not None:
            class_match = or_(class_match, Student.class_name == level.code)
        matches.append(class_match & (func.upper(func.trim(Student.section)) == (tsa.section or "").strip().upper()))
    return (
        db.query(Student)
        .join(User, Student.user_id == User.id)
        .options(contains_eager(Student.user))
        .filter(Student.school_id == teacher.school_id, Student.is_active.is_(True), or_(*matches))
    )


@router.get("/my-locked-students")
def my_locked_students(teacher: Teacher = Depends(get_current_teacher), db: Session = Depends(get_db)):
    """The teacher's own students whose sign-in is locked right now, for the
    "Locked Out" card on My Classes. Only those locked -- the card has
    nothing to show otherwise."""
    lock_minutes = lockout_minutes_for_role("STUDENT")
    q = _teachers_current_students(db, teacher)
    if q is None:
        return {"students": [], "lockMinutes": lock_minutes}
    now = datetime.now(timezone.utc)
    # Locked for everyone, or from some address (R3-1): a child locked out
    # at the school's computers is locked out, whatever home would say.
    address_locked = db.query(SignInFailure.user_id).filter(SignInFailure.locked_until > now)
    locked = (
        q.filter((User.locked_until > now) | User.id.in_(address_locked))
        .order_by(Student.class_name, Student.section, User.full_name)
        .all()
    )
    return {
        "students": [
            {
                "id": s.user.id,
                "fullName": s.user.full_name,
                "className": s.class_name,
                "section": s.section,
            }
            for s in locked
        ],
        # How long a student's lock lasts, so the card says it without a
        # number of its own to go stale.
        "lockMinutes": lock_minutes,
    }


@router.post("/my-students/{student_user_id}/unlock")
@limiter.limit("30/minute")
def unlock_my_student(
    student_user_id: str,
    request: Request,
    teacher: Teacher = Depends(get_current_teacher),
    db: Session = Depends(get_db),
):
    q = _teachers_current_students(db, teacher)
    student = q.filter(Student.user_id == student_user_id).first() if q is not None else None
    if student is None:
        api_error(404, "NOT_FOUND", _NOT_YOUR_STUDENT)
    was_locked = unlock_account(db, student.user, actor=teacher.user, request=request)
    db.commit()
    return {"id": student.user.id, "wasLocked": was_locked, "isLocked": is_locked_anywhere(db, student.user)}


# --- School setup in one workbook, and sign-in slips (#210, 29 Oct 2026) -----------------------
# PHASE8_SCHOOL_SETUP_DESIGN.md. The workbook (Teachers, Students) is checked
# whole and imported all or nothing; teachers get the sections they teach.
# First passwords are returned once, for printing as sign-in slips.

MAX_SETUP_FILE_BYTES = 5 * 1024 * 1024


def _read_setup_upload(file: UploadFile) -> bytes:
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        api_error(422, "VALIDATION_ERROR", "Upload the School Setup workbook (.xlsx).")
    raw = file.file.read(MAX_SETUP_FILE_BYTES + 1)
    if len(raw) > MAX_SETUP_FILE_BYTES:
        api_error(422, "VALIDATION_ERROR", "That file is over 5 MB. The setup workbook needs only names, sections and roll numbers.")
    return raw


def _setup_plan(db: Session, school: School, raw: bytes, *, final: bool = False):
    from app.services import school_setup_service as setup

    try:
        teachers, students = setup.read_workbook(raw)
    except setup.SetupFileError as exc:
        api_error(422, "VALIDATION_ERROR", str(exc))
    return setup.make_plan(db, school, teachers, students, final=final)


@router.get("/setup-template")
def setup_template(
    schoolId: str | None = None,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    from app.services import roster_templates

    school = _resolve_school(db, user, schoolId)
    return Response(
        content=roster_templates.setup_template_bytes(db, school),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="Krama_School_Setup.xlsx"'},
    )


@router.post("/setup/check")
@limiter.limit("20/minute")
def setup_check(
    request: Request,
    schoolId: str | None = Form(default=None),
    file: UploadFile = File(...),
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """What importing the workbook would do, or every problem in it. Writes nothing."""
    school = _resolve_school(db, user, schoolId)
    plan = _setup_plan(db, school, _read_setup_upload(file))
    db.rollback()
    return plan.summary()


def _record_refused_import(db: Session, user: User, request: Request, school: School, *, reason: str, **counts):
    """A refused import is recorded, counts only, never the rows (A14): every
    refusal, including the two that can only happen part-way through
    (Phase 4 Batch 2; they used to leave no trace)."""
    log_audit_event(
        db,
        "roster.school_setup_import_refused",
        user_id=user.id,
        request=request,
        details={"schoolId": school.id, "reason": reason, **counts},
    )
    db.commit()


def _refuse_unimportable(db: Session, user: User, request: Request, school: School, plan, confirm_rows: str | None) -> None:
    """The workbook import's two refusals: rows to fix, or same-name students
    not confirmed. Each writes one audit row (counts only) and stops."""
    if plan.problems:
        summary = plan.summary()
        db.rollback()
        # A refused import is recorded (counts only, never the rows), so
        # importing can't be used quietly to test who is on Krama (A14).
        _record_refused_import(db, user, request, school, reason="problems", problems=len(summary["problems"]))
        api_error(422, "SETUP_HAS_PROBLEMS", "The workbook has rows to fix, so nothing was imported.", details=summary)
    warned = {w.row for w in plan.warnings}
    if warned:
        confirmed = {int(part) for part in (confirm_rows or "").replace(" ", "").split(",") if part.isdigit()}
        if confirmed != warned:
            summary = plan.summary()
            db.rollback()
            _record_refused_import(db, user, request, school, reason="unconfirmed", warnings=len(warned))
            api_error(
                409,
                "SETUP_NEEDS_CONFIRM",
                "Some students in this workbook have the same name as a student in another section. Check each one "
                "and confirm it is a different child before importing.",
                details=summary,
            )


@router.post("/setup/import")
@limiter.limit("10/minute")
def setup_import(
    request: Request,
    response: Response,
    schoolId: str | None = Form(default=None),
    confirmRows: str | None = Form(default=None),
    ownCode: str | None = Form(default=None),
    file: UploadFile = File(...),
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Checks the workbook again and, if every row is right, creates its new
    teachers, students and sections taught in one transaction. Returns the
    new accounts' first passwords, once.

    `confirmRows` (P4-D6, 8 Dec 2026): the Students rows the admin ticked as
    different children, when the check warned that their names are already
    in another section. It must be exactly the rows warned about now, so a
    tick never confirms a row the admin was not shown."""
    school = _resolve_school(db, user, schoolId)
    school_id = school.id
    raw = _read_setup_upload(file)
    # Phase 5 Batch 3 (NEW-P5-3, NEW-P5-4): the first passwords are made and
    # hashed BEFORE the school is locked. The lock below blocks every new row
    # in the school (practice, papers, reports, people), and hashing was 97%
    # of an import's time. So: plan once without the lock and refuse here if
    # the workbook would be refused anyway; check a Super Admin's own code;
    # hash one first password per new person; then lock and plan again, as
    # before, and create.
    from app.services import school_setup_service as setup

    unlocked = _setup_plan(db, school, raw, final=True)
    _refuse_unimportable(db, user, request, school, unlocked, confirmRows)
    # R4-2: after the refusals, before anything is created. Asked on every
    # Super Admin import: it issues first passwords, and gives teachers their
    # sections. Checked BEFORE the hashing, while the code is still current
    # (an import of 2,000 people hashes for minutes on production).
    own_code_if_super_admin(db, user, request, ownCode, failed_event="roster.setup_import_code_failed")
    # Counted BEFORE the commit, from the plan's own fields: the commit
    # expires every loaded row, and reading one afterwards (a student's
    # class, as the plan's summary does) would open a new transaction that
    # stays open through all the hashing (R5-1, Phase 5 re-audit).
    to_prepare = sum(1 for t in unlocked.teachers if t.existing is None) + sum(
        1 for s in unlocked.students if s.existing is None
    )
    # Committed now: the code is spent even if the plan under the lock is
    # refused (a code works once), and the hashing below runs with no
    # transaction open and no connection held, so no row is locked and no
    # idle-in-transaction limit can end the import part-way. Nothing between
    # here and the lock may touch the database or a loaded row.
    db.commit()
    prepared = [
        (password, hash_first_password(password)) for password in (_generate_initial_password("") for _ in range(to_prepare))
    ]
    # One import per school at a time: two at once (two tabs, two admins)
    # would both plan against the same roster and both create everyone.
    # A second import waits here, then plans against what the first made,
    # read afresh.
    db.query(School.id).filter(School.id == school_id).with_for_update().one()
    db.expire_all()
    plan = _setup_plan(db, school, raw, final=True)
    _refuse_unimportable(db, user, request, school, plan, confirmRows)
    try:
        created = setup.apply_plan(db, plan, school=school, creator=user, prepared=prepared)
    except setup.SectionTaken as exc:
        db.rollback()
        _record_refused_import(db, user, request, school, reason="sectionTaken")
        api_error(
            409,
            "SECTION_ALREADY_ASSIGNED",
            f"{exc.label} was given to another teacher while this workbook was being imported, so nothing was "
            "imported. Check the workbook again.",
        )
    except setup.ClassRefused as exc:
        # #294: add_assignment refused a section for a reason the plan made
        # under the lock should already have caught. Said in the admin's
        # words, never as a raw error, and recorded like the other refusals.
        db.rollback()
        _record_refused_import(db, user, request, school, reason="classRefused")
        api_error(
            409,
            "SETUP_CLASS_REFUSED",
            f"{exc.label} can't be given to its teacher just now, so nothing was imported. Check the workbook again.",
        )
    except setup.PersonClash:
        db.rollback()
        _record_refused_import(db, user, request, school, reason="personClash")
        api_error(
            409,
            "SETUP_PERSON_CLASH",
            "A code, email or mobile number in this workbook was given to someone else while it was being imported, "
            "so nothing was imported. Check the workbook again.",
        )
    except ValueError as exc:
        db.rollback()
        api_error(422, "VALIDATION_ERROR", str(exc))
    summary = plan.summary()
    # #291: new students given their section's practice still due.
    summary["practiceGiven"] = plan.practice_given or {"students": 0, "sets": 0}
    log_audit_event(
        db,
        "roster.school_setup_import",
        user_id=user.id,
        request=request,
        details={
            "schoolId": school.id, "newTeachers": summary["newTeachers"], "newStudents": summary["newStudents"],
            "newSectionsTaught": summary["newSectionsTaught"], "practiceGiven": summary["practiceGiven"],
        },
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {**summary, "schoolName": school.name, "created": created}


def _section_students(db: Session, school: School, class_name: str, section: str):
    return (
        db.query(Student, User)
        .join(User, User.id == Student.user_id)
        .filter(
            Student.school_id == school.id,
            func.trim(Student.class_name) == class_name,
            func.upper(func.trim(Student.section)) == section,
        )
        .all()
    )


@router.get("/sections")
def list_sections(
    schoolId: str | None = None,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """Each section of the school: its students, how many have not chosen
    their own password yet, who teaches it what, and which of its class's
    subjects have no teacher yet. Also the school's active teachers, for the
    change dialog and the Teachers tile (#276, #279)."""
    from app.api.school_scope import school_board_ids
    from app.models.curriculum import BoardCourse, ClassLevel
    from app.models.teacher_assignment import TeacherSectionAssignment

    school = _resolve_school(db, user, schoolId)
    sections: dict[tuple[str, str], dict] = {}

    def entry(class_name: str, section: str) -> dict:
        return sections.setdefault((class_name, section), {
            "className": class_name, "section": section, "students": 0, "awaitingFirstSignIn": 0, "teachers": [],
            "subjectsWithoutTeacher": [],
        })

    for student, person in (
        db.query(Student, User).join(User, User.id == Student.user_id)
        .filter(Student.school_id == school.id, Student.is_active.is_(True), User.is_active.is_(True))
    ):
        if not (student.class_name or "").strip() or not (student.section or "").strip():
            continue
        e = entry(student.class_name.strip(), student.section.strip().upper())
        e["students"] += 1
        if person.must_change_password:
            e["awaitingFirstSignIn"] += 1
    for assignment, level, course, teacher, teacher_user in (
        db.query(TeacherSectionAssignment, ClassLevel, BoardCourse, Teacher, User)
        .join(ClassLevel, ClassLevel.id == TeacherSectionAssignment.class_level_id)
        .join(BoardCourse, BoardCourse.id == TeacherSectionAssignment.board_course_id)
        .join(Teacher, Teacher.id == TeacherSectionAssignment.teacher_id)
        .join(User, User.id == Teacher.user_id)
        .filter(TeacherSectionAssignment.school_id == school.id, TeacherSectionAssignment.end_date.is_(None))
    ):
        entry(level.code, assignment.section.strip().upper())["teachers"].append({
            "fullName": teacher_user.full_name,
            "subject": course.display_name,
            "assignmentId": assignment.id,
            "teacherId": teacher.id,
            "startDate": assignment.start_date.isoformat(),
            "classLevelId": level.id,
            "boardCourseId": course.id,
        })

    # The subjects a section's class has on the school's board, by the board
    # family rule every admin read uses. A school with no board set is
    # offered none: the screen says to set the board first.
    allowed = school_board_ids(db, school) if (school.board or "").strip() else set()
    courses_by_class: dict[str, list[tuple[ClassLevel, BoardCourse]]] = {}
    if allowed:
        for course, level in (
            db.query(BoardCourse, ClassLevel)
            .join(ClassLevel, ClassLevel.id == BoardCourse.class_level_id)
            .filter(BoardCourse.board_id.in_(allowed), BoardCourse.status != "ARCHIVED")
            .order_by(BoardCourse.display_name)
        ):
            courses_by_class.setdefault(level.code, []).append((level, course))
    # A new teacher can't start before the previous one finished (#276).
    # As assign_teacher_to_section, a class that ended on its own start day
    # (one that never began) holds no one back, so it gives no date; its
    # section is still listed.
    last_end: dict[tuple[str, str, str], date | None] = {}
    for class_level_id, section, course_id, ended in (
        db.query(
            TeacherSectionAssignment.class_level_id,
            TeacherSectionAssignment.section,
            TeacherSectionAssignment.board_course_id,
            func.max(
                case(
                    (
                        TeacherSectionAssignment.end_date > TeacherSectionAssignment.start_date,
                        TeacherSectionAssignment.end_date,
                    ),
                    else_=None,
                )
            ),
        )
        .filter(TeacherSectionAssignment.school_id == school.id, TeacherSectionAssignment.end_date.isnot(None))
        .group_by(
            TeacherSectionAssignment.class_level_id,
            TeacherSectionAssignment.section,
            TeacherSectionAssignment.board_course_id,
        )
    ):
        key = (class_level_id, section.strip().upper(), course_id)
        last_end[key] = max((d for d in (last_end.get(key), ended) if d is not None), default=None)
    # A section that has had a teacher stays listed after its last one is
    # ended, so a new one can be assigned from here.
    if last_end:
        codes = dict(
            db.query(ClassLevel.id, ClassLevel.code)
            .filter(ClassLevel.id.in_({key[0] for key in last_end}))
            .all()
        )
        for class_level_id, section, _course in last_end:
            if class_level_id in codes:
                entry(codes[class_level_id], section.strip().upper())
    for e in sections.values():
        taught = {t["boardCourseId"] for t in e["teachers"]}
        e["subjectsWithoutTeacher"] = [
            {
                "subject": course.display_name,
                "classLevelId": level.id,
                "boardCourseId": course.id,
                "earliestStart": (
                    last_end[(level.id, e["section"], course.id)].isoformat()
                    if last_end.get((level.id, e["section"], course.id)) is not None
                    else None
                ),
            }
            for level, course in courses_by_class.get(e["className"], [])
            if course.id not in taught
        ]
        e["teachers"].sort(key=lambda t: t["subject"])

    active = (
        db.query(Teacher, User)
        .join(User, User.id == Teacher.user_id)
        .filter(Teacher.school_id == school.id, Teacher.is_active.is_(True), User.is_active.is_(True))
        .order_by(User.full_name)
        .all()
    )

    def order(e):
        return (int(e["className"]) if e["className"].isdigit() else 99, e["className"], e["section"])

    return {
        "schoolName": school.name,
        "boardSet": bool((school.board or "").strip()),
        "sections": sorted(sections.values(), key=order),
        "teachers": [{"id": t.id, "fullName": u.full_name, "code": t.teacher_code} for t, u in active],
        "activeTeachers": len(active),
    }


class SectionSlipsRequest(BaseModel):
    className: str
    section: str
    schoolId: str | None = None
    ownCode: str | None = None  # R4-2: a Super Admin's own code


@router.post("/sections/slips")
@limiter.limit("10/minute")
def section_slips(
    payload: SectionSlipsRequest,
    request: Request,
    response: Response,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    """New first passwords and slips for a section's students who have not
    chosen their own password yet (a printed slip lost before the first
    day can't be shown again: passwords are kept only as hashes). Anyone
    who has chosen their own is left alone; reset them one by one on People."""
    from app.services import school_setup_service as setup

    school = _resolve_school(db, user, payload.schoolId)
    class_name, section = payload.className.strip(), payload.section.strip().upper()
    if not class_name or not section:
        api_error(422, "VALIDATION_ERROR", "Choose a section.")
    own_code_if_super_admin(db, user, request, payload.ownCode, failed_event="roster.section_slips_code_failed")
    slips, skipped = [], 0
    now = datetime.now(timezone.utc)
    for student, person in _section_students(db, school, class_name, section):
        if not student.is_active or not person.is_active:
            continue
        if not person.must_change_password:
            skipped += 1
            continue
        password = _generate_initial_password(person.full_name)
        person.password_hash = hash_first_password(password)
        person.password_changed_at = now
        clear_all_sign_in_locks(db, person)
        revoke_all_sessions_for_user(db, person.id)
        # On the student's own trail too, as a one-by-one reset on People is.
        log_audit_event(db, "auth.password_reset_by_admin", user_id=person.id, details={"byRole": user.role})
        slips.append({
            "role": "STUDENT", "fullName": person.full_name, "code": student.student_code, "initialPassword": password,
            "className": class_name, "section": section, "rollNumber": student.roll_number, "teaches": [],
        })
    if not slips and not skipped:
        api_error(404, "NOT_FOUND", "That section has no students.")
    slips.sort(key=setup.slip_order)  # before the commit: nothing after it can fail
    log_audit_event(
        db,
        "roster.section_slips_reissued",
        user_id=user.id,
        request=request,
        details={"schoolId": school.id, "className": class_name, "section": section, "reissued": len(slips), "alreadySignedIn": skipped},
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"schoolName": school.name, "slips": slips, "alreadySignedIn": skipped}
