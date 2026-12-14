"""Unassigned Marking (NEW-P4-4, 14 Dec 2026): the written work in a school
that no teacher can mark now. marking_gap_service has the rule.

A school admin sees their own school's and marks it (practice through the
tracker's audited /grades route, a mock paper on its own Marking tab). A
Super Admin sees one school at a time, read-only on screen (Shailesh, 14 Dec
2026); the practice /grades API's older Super Admin permission is unchanged
(NEW-P44-3). Another school's id answers like a made-up one (school_scope).
A GET that writes: it hands in timed-out mock sittings, as opening a
paper's Marking does."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.school_scope import admin_school
from app.database import get_db
from app.dependencies import require_roles
from app.models import User
from app.services import marking_gap_service

router = APIRouter(prefix="/api/marking", tags=["marking"])


@router.get("/without-teacher")
def marking_without_teacher(
    schoolId: str | None = None,
    user: User = Depends(require_roles("ADMIN", "SUPER_ADMIN")),
    db: Session = Depends(get_db),
):
    school = admin_school(db, user, schoolId)
    out = marking_gap_service.unmarked_without_teacher(db, school.id)
    # The list hands in timed-out mock sittings, as opening a paper's
    # Marking does; keep that.
    db.commit()
    return {
        "school": {"id": school.id, "name": school.name},
        "canMark": user.role == "ADMIN",
        **out,
    }
