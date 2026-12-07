"""A child's PDF on an answer (#237, 17 Nov 2026): working, a drawing, a
longer explanation, attached under a question that asks for one.

The rules, from his call of the same day:
  * PDF only, up to 15 pages, and up to the per-file limit (10 MB since
    Phase 3, A-009; a setting, app/core/config.py);
  * a student's files together, and a school's, stay within their own limits
    (A-009, his D7 call: 50 MB and 500 MB, also settings);
  * one file per answer; a new upload replaces the old one, until the practice
    is submitted or the paper handed in, after which the file is locked;
  * seen by the child, their teacher and the school's admin; never by another
    school, and not by the Super Admin;
  * a file is only ever served through the app (sign-in and role checks),
    never by a public link;
  * when an answer goes, its file goes with it, through drop_attachments
    (A-009): stored_files has no link to its owner, so a delete that left the
    bytes behind would keep them for ever.

Where the bytes are kept is app/services/file_storage.py's business.
"""
import hashlib
import io
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core import config
from app.core.errors import api_error
from app.models import AnswerAttachment, Question, Student, User
from app.models.learning import AttemptAnswer
from app.services import file_storage, learning_service, upload_rule_service

_MB = 1024 * 1024
MAX_BYTES = config.UPLOAD_MAX_FILE_MB * _MB
STUDENT_BUDGET_BYTES = config.UPLOAD_STUDENT_BUDGET_MB * _MB
SCHOOL_BUDGET_BYTES = config.UPLOAD_SCHOOL_BUDGET_MB * _MB
MAX_PAGES = 15
MAX_FILENAME = 120

TOO_BIG = f"That file is too big. A PDF can be up to {config.UPLOAD_MAX_FILE_MB} MB."
STUDENT_SPACE_FULL = "Your space for uploaded work is full, so this PDF can't be saved. Please tell your teacher."
SCHOOL_SPACE_FULL = "Your school's space for uploaded work is full, so this PDF can't be saved. Please tell your teacher."
_UNSAFE = "That PDF can't be accepted. Please make a plain PDF with a scanner app."

# --- what a PDF may do (A-024) ------------------------------------------------------------
# Read from the parsed document, never by searching the raw bytes: a search
# misses anything inside a compressed object stream or behind an escaped
# name (/J#61vaScript), and refuses a harmless file that merely mentions a
# word. An allow-list, not a deny-list: a phone or scanner-app PDF has no
# actions at all, a PDF saved from a word processor has page jumps and web
# links, and anything else (a script, launching a program, a form that
# submits or imports, a hidden-field trick, a sound or film) has no place
# in a child's working. Anything that can't be read is refused too.
# Where an action may sit, and what it may do there. A link a child clicks
# may jump to a page or open a web address; anything that runs by itself
# (on opening the file, on showing a page, on a field) may only jump to a
# page, as a web address opened unasked is not a plain PDF either.
_LINK_ACTIONS = frozenset({"/GoTo", "/URI"})
_AUTOMATIC_ACTIONS = frozenset({"/GoTo"})
_UNSAFE_ANNOTATIONS = frozenset({"/FileAttachment", "/RichMedia", "/Screen", "/Movie", "/Sound", "/3D"})
# The server runs one worker, so the walk is bounded: pages are already at
# most MAX_PAGES when it starts, and every action looked at, however it is
# reached (a /Next chain can fan out into a tree), counts towards one limit
# for the whole file.
MAX_ANNOTATIONS_PER_PAGE = 500
MAX_ACTIONS = 200
# Bookmarks (the outline) are walked too (R3-2, 4 Dec 2026): a bookmark can
# carry any action, and the walk used to skip them. Bounded like the rest.
MAX_OUTLINE_ITEMS = 2000
# A link may open a web page or start an email, nothing else (R3-2): a
# "javascript:" or "file:" address is a script or a program, not a link.
# Read without case or surrounding spaces; an address with no scheme at all
# ("www.example.com") is refused too, since a reader may treat it as a file.
_LINK_SCHEMES = ("http:", "https:", "mailto:")


class _UnsafePdf(Exception):
    pass


def _obj(value):
    """The object itself: pypdf's .get() hands back an indirect reference
    unresolved, so every value read in the walk goes through this."""
    return value.get_object() if hasattr(value, "get_object") else value


class _Walk:
    def __init__(self) -> None:
        self.actions = 0

    def action(self, value, allowed: frozenset) -> None:
        """One action dictionary and every action chained after it (/Next)."""
        from pypdf.generic import ArrayObject, DictionaryObject

        pending = [value]
        while pending:
            self.actions += 1
            if self.actions > MAX_ACTIONS:
                raise _UnsafePdf
            action = _obj(pending.pop())
            if not isinstance(action, DictionaryObject) or _obj(action.get("/S")) not in allowed:
                raise _UnsafePdf
            if _obj(action.get("/S")) == "/URI":
                address = _obj(action.get("/URI"))
                text = (
                    bytes(address).decode("latin-1", "replace") if isinstance(address, bytes) else str(address or "")
                ).strip().lower()
                if not text.startswith(_LINK_SCHEMES):
                    raise _UnsafePdf
            following = _obj(action.get("/Next"))
            if following is not None:
                pending.extend(following if isinstance(following, ArrayObject) else [following])

    def triggers(self, value) -> None:
        """An /AA dictionary: actions that run by themselves."""
        from pypdf.generic import DictionaryObject

        triggers = _obj(value)
        if triggers is None:
            return
        if not isinstance(triggers, DictionaryObject):
            raise _UnsafePdf
        for action in triggers.values():
            self.action(action, _AUTOMATIC_ACTIONS)


def _check_outline(walk: "_Walk", catalog) -> None:
    """Every bookmark's action, as a link's (R3-2). A bookmark is clicked, so
    it may jump to a page or open a web address; it is reached through
    /First (its first child) and /Next (its next sibling), and a broken or
    looping tree is refused rather than walked for ever."""
    from pypdf.generic import DictionaryObject

    outlines = _obj(catalog.get("/Outlines"))
    if outlines is None:
        return
    if not isinstance(outlines, DictionaryObject):
        raise _UnsafePdf
    pending = [outlines.get("/First")]
    seen: set[int] = set()
    items = 0
    while pending:
        reference = pending.pop()
        item = _obj(reference)
        if item is None:
            continue
        if not isinstance(item, DictionaryObject):
            raise _UnsafePdf
        key = id(item) if not hasattr(reference, "idnum") else reference.idnum
        if key in seen:
            raise _UnsafePdf
        seen.add(key)
        items += 1
        if items > MAX_OUTLINE_ITEMS:
            raise _UnsafePdf
        if item.get("/A") is not None:
            walk.action(item.get("/A"), _LINK_ACTIONS)
        pending.append(item.get("/Next"))
        pending.append(item.get("/First"))


def _check_active_content(reader) -> None:
    """Raises _UnsafePdf for anything a plain PDF of a child's working never has."""
    from pypdf.generic import ArrayObject, DictionaryObject

    walk = _Walk()
    catalog = _obj(reader.trailer["/Root"])
    if not isinstance(catalog, DictionaryObject):
        raise _UnsafePdf
    opening = _obj(catalog.get("/OpenAction"))
    if opening is not None and not isinstance(opening, ArrayObject):  # an array is a page to open at
        walk.action(opening, _AUTOMATIC_ACTIONS)
    walk.triggers(catalog.get("/AA"))
    names = _obj(catalog.get("/Names"))
    if names is not None and (not isinstance(names, DictionaryObject) or "/JavaScript" in names or "/EmbeddedFiles" in names):
        raise _UnsafePdf
    # A fillable form: its fields can carry scripts that never appear on a
    # page (a parent field's own actions), and a scan has none.
    form = _obj(catalog.get("/AcroForm"))
    if form is not None:
        if not isinstance(form, DictionaryObject) or "/XFA" in form or _obj(form.get("/Fields")):
            raise _UnsafePdf
    _check_outline(walk, catalog)
    for page in reader.pages:
        walk.triggers(page.get("/AA"))
        annotations = _obj(page.get("/Annots"))
        if annotations is None:
            continue
        if not isinstance(annotations, ArrayObject) or len(annotations) > MAX_ANNOTATIONS_PER_PAGE:
            raise _UnsafePdf
        for item in annotations:
            annotation = _obj(item)
            if not isinstance(annotation, DictionaryObject) or _obj(annotation.get("/Subtype")) in _UNSAFE_ANNOTATIONS:
                raise _UnsafePdf
            if annotation.get("/A") is not None:
                walk.action(annotation.get("/A"), _LINK_ACTIONS)
            walk.triggers(annotation.get("/AA"))


def check_pdf(data: bytes) -> int:
    """The page count of a good PDF; a 422 in plain words otherwise."""
    if not data:
        api_error(422, "VALIDATION_ERROR", "That file is empty.")
    if len(data) > MAX_BYTES:
        api_error(422, "FILE_TOO_LARGE", TOO_BIG)
    if data.lstrip()[:5] != b"%PDF-":
        api_error(422, "NOT_A_PDF", "Please attach a PDF. A photo can be turned into a PDF with a scanner app.")
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            api_error(422, "NOT_A_PDF", "That PDF is locked with a password. Please attach one without a password.")
        pages = len(reader.pages)
    except (PyPdfError, ValueError, KeyError, OSError, RecursionError, TypeError, AttributeError):
        api_error(422, "NOT_A_PDF", "We couldn't read that PDF. Please make it again with a scanner app.")
    if pages < 1:
        api_error(422, "NOT_A_PDF", "That PDF has no pages.")
    if pages > MAX_PAGES:
        api_error(422, "TOO_MANY_PAGES", f"That PDF has {pages} pages. Please keep it to {MAX_PAGES} pages or fewer.")
    try:
        _check_active_content(reader)
    except Exception:  # noqa: BLE001 -- _UnsafePdf, or anything the walk can't read: refused, never let through
        api_error(422, "UNSAFE_PDF", _UNSAFE)
    return pages


def clean_filename(name: str | None) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[^A-Za-z0-9._ ()-]", "_", base).strip(" .") or "working.pdf"
    if not base.lower().endswith(".pdf"):
        base += ".pdf"
    if len(base) > MAX_FILENAME:
        base = base[: MAX_FILENAME - 4] + ".pdf"
    return base


def info(attachment: AnswerAttachment | None) -> dict | None:
    if attachment is None:
        return None
    return {
        "id": attachment.id,
        "filename": attachment.filename,
        "sizeBytes": attachment.size_bytes,
        "pageCount": attachment.page_count,
        "uploadedAt": attachment.created_at.isoformat() if attachment.created_at else None,
    }


def question_rule(question: Question) -> str:
    return upload_rule_service.rule_of(question)


def require_takes_upload(question: Question) -> None:
    if question_rule(question) == "NONE":
        api_error(422, "NO_UPLOAD_HERE", "This question doesn't take a PDF.")


# --- space used (A-009) -----------------------------------------------------------------------


def student_stored_bytes(db: Session, student_id: str) -> int:
    return int(
        db.query(func.coalesce(func.sum(AnswerAttachment.size_bytes), 0))
        .filter(AnswerAttachment.student_id == student_id)
        .scalar()
        or 0
    )


def school_stored_bytes(db: Session, school_id: str) -> int:
    return int(
        db.query(func.coalesce(func.sum(AnswerAttachment.size_bytes), 0))
        .join(Student, Student.id == AnswerAttachment.student_id)
        .filter(Student.school_id == school_id)
        .scalar()
        or 0
    )


def stored_bytes_by_school(db: Session) -> dict[str, int]:
    """For the Super Admin's Reports: each school's uploaded work, in bytes."""
    rows = (
        db.query(Student.school_id, func.sum(AnswerAttachment.size_bytes))
        .join(Student, Student.id == AnswerAttachment.student_id)
        .group_by(Student.school_id)
        .all()
    )
    return {school_id: int(total or 0) for school_id, total in rows}


def _check_space(db: Session, student: Student, existing: AnswerAttachment | None, size: int) -> None:
    """Refuses a file that would take the student, or the school, past its
    limit. The file being replaced no longer counts, so replacing one file
    with another of the same size is never refused."""
    freed = existing.size_bytes if existing is not None else 0
    if student_stored_bytes(db, student.id) - freed + size > STUDENT_BUDGET_BYTES:
        api_error(422, "UPLOAD_SPACE_FULL", STUDENT_SPACE_FULL)
    if school_stored_bytes(db, student.school_id) - freed + size > SCHOOL_BUDGET_BYTES:
        api_error(422, "UPLOAD_SPACE_FULL", SCHOOL_SPACE_FULL)


def _store(db: Session, student: Student, user: User, question: Question, data: bytes, filename: str, pages: int,
           *, attempt_answer_id: str | None = None, mock_answer_id: str | None = None) -> AnswerAttachment:
    """Saves the bytes and the record, replacing what the answer had."""
    column = AnswerAttachment.attempt_answer_id if attempt_answer_id else AnswerAttachment.mock_answer_id
    existing = db.query(AnswerAttachment).filter(column == (attempt_answer_id or mock_answer_id)).first()
    _check_space(db, student, existing, len(data))
    storage = file_storage.get_storage()
    key = f"answers/{student.id}/{uuid.uuid4().hex}.pdf"
    storage.save(db, key, data)
    if existing is not None:
        file_storage.get_storage(existing.storage_backend).delete(db, existing.storage_key)
        db.delete(existing)
        db.flush()
    record = AnswerAttachment(
        student_id=student.id,
        question_id=question.id,
        attempt_answer_id=attempt_answer_id,
        mock_answer_id=mock_answer_id,
        filename=clean_filename(filename),
        content_type="application/pdf",
        size_bytes=len(data),
        page_count=pages,
        sha256=hashlib.sha256(data).hexdigest(),
        storage_backend=storage.name,
        storage_key=key,
        uploaded_by_user_id=user.id,
    )
    db.add(record)
    db.flush()
    return record


def _drop(db: Session, attachment: AnswerAttachment) -> None:
    file_storage.get_storage(attachment.storage_backend).delete(db, attachment.storage_key)
    db.delete(attachment)
    db.flush()


def drop_attachments(db: Session, *, attempt_answer_ids=None, mock_answer_ids=None, student_ids=None) -> tuple[int, int]:
    """Deletes every file on these practice answers, mock answers or
    students: the bytes, through the storage each file was saved with, then
    the record. Call it BEFORE deleting the answers or the students: the
    database's cascade removes the records but never the bytes, which have
    no link to their owner (A-009). Returns (files, bytes) for the caller's
    audit row. Does not commit."""
    clauses = []
    if attempt_answer_ids:
        clauses.append(AnswerAttachment.attempt_answer_id.in_(list(attempt_answer_ids)))
    if mock_answer_ids:
        clauses.append(AnswerAttachment.mock_answer_id.in_(list(mock_answer_ids)))
    if student_ids:
        clauses.append(AnswerAttachment.student_id.in_(list(student_ids)))
    if not clauses:
        return 0, 0
    rows = db.query(AnswerAttachment).filter(or_(*clauses)).all()
    total = 0
    for row in rows:
        total += row.size_bytes or 0
        _drop(db, row)
    return len(rows), total


def read_bytes(db: Session, attachment: AnswerAttachment) -> bytes | None:
    return file_storage.get_storage(attachment.storage_backend).read(db, attachment.storage_key)


# --- practice --------------------------------------------------------------------------------


def _practice_answer(db: Session, student: Student, attempt_id: str, question_id: str) -> tuple[AttemptAnswer, Question]:
    attempt = learning_service._get_owned_attempt(db, student, attempt_id)
    if attempt.status != "IN_PROGRESS":
        api_error(409, "ATTEMPT_LOCKED", "This attempt has already been submitted and can no longer be changed.")
    activity = attempt.assignment_target.assignment.learning_activity
    if question_id not in learning_service._activity_question_ids(db, activity.id):
        api_error(422, "VALIDATION_ERROR", "That question isn't part of this practice.")
    question = db.get(Question, question_id)
    answer = (
        db.query(AttemptAnswer)
        .filter(AttemptAnswer.attempt_id == attempt.id, AttemptAnswer.question_id == question_id)
        .first()
    )
    if answer is None:
        answer = AttemptAnswer(
            attempt_id=attempt.id, question_id=question_id, max_score=question.marks, answered_at=datetime.now(UTC)
        )
        db.add(answer)
        db.flush()
    return answer, question


def attach_to_attempt(db: Session, student: Student, user: User, attempt_id: str, question_id: str,
                      filename: str | None, data: bytes) -> AnswerAttachment:
    answer, question = _practice_answer(db, student, attempt_id, question_id)
    require_takes_upload(question)
    pages = check_pdf(data)
    record = _store(db, student, user, question, data, filename or "", pages, attempt_answer_id=answer.id)
    db.commit()
    return record


def remove_from_attempt(db: Session, student: Student, attempt_id: str, question_id: str) -> None:
    answer, _question = _practice_answer(db, student, attempt_id, question_id)
    existing = db.query(AnswerAttachment).filter(AnswerAttachment.attempt_answer_id == answer.id).first()
    if existing is not None:
        _drop(db, existing)
    db.commit()


def for_attempt_answers(db: Session, answer_ids: list[str]) -> dict[str, AnswerAttachment]:
    if not answer_ids:
        return {}
    rows = db.query(AnswerAttachment).filter(AnswerAttachment.attempt_answer_id.in_(answer_ids)).all()
    return {row.attempt_answer_id: row for row in rows}


def for_mock_answers(db: Session, answer_ids: list[str]) -> dict[str, AnswerAttachment]:
    if not answer_ids:
        return {}
    rows = db.query(AnswerAttachment).filter(AnswerAttachment.mock_answer_id.in_(answer_ids)).all()
    return {row.mock_answer_id: row for row in rows}


# --- mock papers -----------------------------------------------------------------------------


def attach_to_mock(db: Session, student: Student, user: User, paper_id: str, question_id: str,
                   filename: str | None, data: bytes) -> tuple[AnswerAttachment, str | None]:
    """(the file, the half of an either/or pair now chosen or None)."""
    from app.services import mock_sitting_service

    answer, question = mock_sitting_service.answer_for_upload(db, student, paper_id, question_id)
    require_takes_upload(question)
    pages = check_pdf(data)
    record = _store(db, student, user, question, data, filename or "", pages, mock_answer_id=answer.id)
    answer.answered_at = datetime.now(UTC)
    # Attaching a PDF answers the question, so it chooses this half of an
    # either/or pair exactly as typing would (A-013). After _store, so a
    # rejected file never chooses a half.
    chosen = mock_sitting_service.chose_by_answering(db, answer)
    db.commit()
    return record, chosen


def remove_from_mock(db: Session, student: Student, paper_id: str, question_id: str) -> None:
    from app.services import mock_sitting_service

    answer, _question = mock_sitting_service.answer_for_upload(db, student, paper_id, question_id)
    existing = db.query(AnswerAttachment).filter(AnswerAttachment.mock_answer_id == answer.id).first()
    if existing is not None:
        _drop(db, existing)
    db.commit()
