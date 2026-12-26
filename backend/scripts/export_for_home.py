"""Copies one course's questions into a file for Krama Home (26 Dec 2026).

Krama Home is a separate product with its own database. This is the only
bridge between the two, and it goes one way: it READS this database and
writes a file on this computer. Krama Home loads that file. Nothing here can
change the school's data: the whole run is one transaction the database
itself keeps read-only.

What goes in the file is listed below, column by column (GOES), and so is
what does not, with the reason (STAYS). A test compares the two lists with
the tables, so a new column goes nowhere until somebody decides. No person,
school or class is ever read: the tables that hold them are not asked, and
"who approved it" becomes how it was approved.

Run from backend/ with the school's own environment active:

    python scripts/export_for_home.py

It asks for the database address with a hidden prompt (Render: the school's
Postgres, Connections, External Database URL), prints a report, and asks for
YES before it writes the file into Krama_Home_Content, beside the project
folder. The address is never printed or kept. If this window will not paste
into a hidden prompt, set it in PowerShell first, still hidden, and run the
script again:

    $a = Read-Host "Paste the address" -AsSecureString
    $env:SCHOOL_DATABASE_ADDRESS = [Net.NetworkCredential]::new("", $a).Password
    python scripts/export_for_home.py
    Remove-Item Env:SCHOOL_DATABASE_ADDRESS

The same questions always give the same file, byte for byte, and the file's
name ends with its own fingerprint. So an export never replaces a different
one.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import sys
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

if __name__ == "__main__":
    # app.core.config will not load without this or the live server's own
    # secrets. Nothing of the app's settings is used here, and the app's own
    # database connection is never opened.
    os.environ["ENVIRONMENT"] = "development"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from app.models import (
    Board,
    BoardCourse,
    Chapter,
    ClassLevel,
    ConceptLesson,
    CurriculumVersion,
    Discipline,
    MisconceptionReview,
    PrerequisiteLink,
    Question,
)
from app.services import question_approval_service as approvals
from app.services import upload_rule_service

FORMAT = 1
ADDRESS_VARIABLE = "SCHOOL_DATABASE_ADDRESS"
CONTENT_FOLDER = Path(__file__).resolve().parents[3] / "Krama_Home_Content"

# --- what goes, and what stays -------------------------------------------------

GOES = {
    Board: ("code",),
    ClassLevel: ("code",),
    Discipline: ("code",),
    CurriculumVersion: ("code", "label"),
    BoardCourse: ("code", "display_name", "status"),
    Chapter: ("code", "chapter_no", "title", "sequence", "status"),
    ConceptLesson: (
        "code",
        "title",
        "learning_outcome",
        "prerequisite_note",
        "priority_misconception",
        "sequence",
        "estimated_minutes",
        "status",
    ),
    PrerequisiteLink: ("minimum_mastery", "rescue_activity_note"),
    MisconceptionReview: ("tag_key", "status", "shown_note", "next_step"),
    Question: (
        "code",
        "assignment_code",
        "stage",
        "difficulty",
        "competency",
        "question_type",
        "stem",
        "option_a",
        "option_b",
        "option_c",
        "option_d",
        "correct_answer",
        "accepted_variants",
        "hint",
        "explanation",
        "misconception_tag",
        "marks",
        "time_seconds",
        "auto_gradable",
        "shuffle_options",
        "response_format",
        "media_required",
        "status",
        "quality_status",
        "quality_flags",
        "upload_rule",
        "answer_unit",
        "unit_rule",
        "allow_unit_conversion",
        "numeric_tolerance",
        "decimal_places",
        "unit_mark",
        "figure",
    ),
}

_NUMBER = "an inside number; the file joins things by their codes"
_A_PERSON = "a person"
_CLOCK = "when a row was made or touched, which says nothing about the content"
_SAID = "the file says this another way"

STAYS = {
    Board: {"id": _NUMBER, "display_name": _SAID, "is_active": _SAID, "created_at": _CLOCK, "updated_at": _CLOCK},
    ClassLevel: {"id": _NUMBER, "display_name": _SAID, "display_order": _SAID},
    Discipline: {"id": _NUMBER, "display_name": _SAID, "subject_group_id": _NUMBER},
    CurriculumVersion: {
        "id": _NUMBER,
        "board_id": _NUMBER,
        "status": _SAID,
        "effective_from": "the school calendar's",
        "effective_to": "the school calendar's",
        "created_at": _CLOCK,
        "updated_at": _CLOCK,
    },
    BoardCourse: {
        "id": _NUMBER,
        "board_id": _NUMBER,
        "class_level_id": _NUMBER,
        "created_at": _CLOCK,
        "updated_at": _CLOCK,
    },
    Chapter: {
        "id": _NUMBER,
        "discipline_id": _NUMBER,
        "board_course_id": _NUMBER,
        "curriculum_version_id": _NUMBER,
        "term_id": "the school calendar's",
        "source_reference": "a file's place on somebody's computer, which can hold their name",
        "created_by": _A_PERSON,
        "updated_by": _A_PERSON,
        "created_at": _CLOCK,
        "updated_at": _CLOCK,
    },
    ConceptLesson: {"id": _NUMBER, "chapter_id": _NUMBER, "created_at": _CLOCK, "updated_at": _CLOCK},
    PrerequisiteLink: {
        "id": _NUMBER,
        "concept_lesson_id": _NUMBER,
        "prerequisite_concept_lesson_id": _NUMBER,
        "created_at": _CLOCK,
    },
    MisconceptionReview: {
        "id": _NUMBER,
        "concept_lesson_id": _NUMBER,
        "reviewed_by": _A_PERSON,
        "workbook_sha256": "a fingerprint of a file Krama Home never sees",
        "created_at": _CLOCK,
        "updated_at": _CLOCK,
    },
    Question: {
        "id": _NUMBER,
        "concept_lesson_id": _NUMBER,
        "repeat_of_id": "is_repeat and repeat_of say it, by code",
        "origin": "only the bank's own questions go",
        "teacher_note": "written for a teacher, and some name a person",
        "source_alignment": "names another product",
        "approved_by_user_id": _A_PERSON,
        "approved_at": "in approval",
        "approval_source": "in approval",
        "sent_back_at": "read, and written in one form of time",
        "quality_checked_at": _CLOCK,
        "created_at": _CLOCK,
        "updated_at": _CLOCK,
    },
}

# How a question was approved, in words. By the ROUTE and never by whether a
# user is recorded: the Approve and Publish button records who pressed it, and
# that person read no question.
A_PERSON = "a person"
THE_CHECKS = "the quality checks"
A_SCRIPT = "a script"
NOT_RECORDED = "not recorded"
APPROVED_BY = {
    approvals.SOURCE_REVIEW_SCREEN: A_PERSON,
    approvals.SOURCE_SIGN_OFF: A_PERSON,
    approvals.SOURCE_BULK: THE_CHECKS,
    approvals.SOURCE_PUBLISH_SCRIPT: THE_CHECKS,
    approvals.SOURCE_IMPORT: A_SCRIPT,
    approvals.SOURCE_CONTENT_EDIT: A_SCRIPT,
    approvals.SOURCE_PATTERN: A_SCRIPT,
}

# The types learning_service marks by itself; any other waits for a teacher.
MARKED_BY_THE_PLATFORM = frozenset({"Single Select", "Multi Select", "Numeric Entry", "Text Entry", "Ordering"})

# Not proof of a person, but worth a look: an email or web address, or a place
# on somebody's computer, inside a wording.
_WORTH_A_LOOK = re.compile(r"\S@\S|https?:|www\.|[A-Za-z]:\\|/(?:home|Users)/")


class Refusal(Exception):
    """A reason to stop, said in words for the person at the keyboard."""


# --- reading -------------------------------------------------------------------


@contextmanager
def reading_only(engine):
    """One transaction that sees one moment and that the database itself will
    not let write. If the database doesn't say so, nothing is read."""
    postgres = engine.dialect.name == "postgresql"
    with engine.connect() as connection:
        if postgres:
            connection = connection.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
            held = connection.execute(text("SHOW transaction_read_only")).scalar() == "on"
        else:  # The tests' other database.
            connection.execute(text("PRAGMA query_only = ON"))
            held = connection.execute(text("PRAGMA query_only")).scalar() == 1
        try:
            if not held:
                raise Refusal("The database did not agree to be read only, so nothing was read.")
            yield connection
        finally:
            connection.rollback()
            if not postgres:
                connection.execute(text("PRAGMA query_only = OFF"))


def _columns(model, *also):
    """The columns that may go, and the few a step here needs to join by."""
    table = model.__table__
    return [table.c[name] for name in (*GOES[model], *also)]


def _going(model, row) -> dict:
    return {name: row[name] for name in GOES[model]}


def _utc(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _only(rows, what: str):
    if len(rows) != 1:
        raise Refusal(f"Expected one {what} and found {len(rows)}, so nothing was exported.")
    return rows[0]


def needs_a_person(question) -> bool:
    """Whether full marks need a teacher: there is none in Krama Home."""
    return (
        upload_rule_service.teacher_marked(question)
        or (question.question_type or "").strip() not in MARKED_BY_THE_PLATFORM
        or upload_rule_service.rule_of(question) == "REQUIRED"
    )


def _approval(row) -> dict | None:
    route = row["approval_source"]
    if route is None:
        if row["status"] not in approvals.APPROVED_STATUSES:
            return None
        by = NOT_RECORDED
    elif route in APPROVED_BY:
        by = APPROVED_BY[route]
    else:
        raise Refusal(f"{row['code']} was approved by a route this script doesn't know, so nothing was exported.")
    return {"by": by, "route": route, "at": _utc(row["approved_at"])}


def read_course(connection, board: str, class_level: str) -> tuple[dict, dict]:
    """(what goes in the file, what the report says was left out)."""

    def rows(statement) -> list[dict]:
        return [dict(row) for row in connection.execute(statement).mappings()]

    boards, levels, courses = Board.__table__, ClassLevel.__table__, BoardCourse.__table__
    course = _only(
        rows(
            select(*_columns(BoardCourse, "id"))
            .join(boards, courses.c.board_id == boards.c.id)
            .join(levels, courses.c.class_level_id == levels.c.id)
            .where(boards.c.code == board, levels.c.code == class_level)
        ),
        f"{board} Class {class_level} course",
    )

    chapters = rows(select(*_columns(Chapter, "id", "discipline_id", "curriculum_version_id"))
                    .where(Chapter.__table__.c.board_course_id == course["id"]))
    if not chapters:
        raise Refusal(f"{board} Class {class_level} has no chapters, so nothing was exported.")
    subject = _only(
        rows(select(*_columns(Discipline))
             .where(Discipline.__table__.c.id.in_({c["discipline_id"] for c in chapters}))),
        "subject in this course",
    )
    edition = _only(
        rows(select(*_columns(CurriculumVersion))
             .where(CurriculumVersion.__table__.c.id.in_({c["curriculum_version_id"] for c in chapters}))),
        "syllabus edition in this course",
    )
    chapters.sort(key=lambda c: c["code"])
    chapter_code = {c["id"]: c["code"] for c in chapters}

    lessons = ConceptLesson.__table__
    skills = rows(select(*_columns(ConceptLesson, "id", "chapter_id")).where(lessons.c.chapter_id.in_(chapter_code)))
    skills.sort(key=lambda s: (chapter_code[s["chapter_id"]], s["sequence"], s["code"]))
    place = {s["id"]: (chapter_code[s["chapter_id"]], s["code"]) for s in skills}

    in_course = select(lessons.c.id).where(lessons.c.chapter_id.in_(chapter_code))

    notes: dict[str, list[dict]] = {}
    reviews = MisconceptionReview.__table__
    for row in rows(select(*_columns(MisconceptionReview, "concept_lesson_id"))
                    .where(reviews.c.concept_lesson_id.in_(in_course))):
        notes.setdefault(row["concept_lesson_id"], []).append(_going(MisconceptionReview, row))

    links, links_outside = [], []
    edges = PrerequisiteLink.__table__
    for row in rows(select(*_columns(PrerequisiteLink, "concept_lesson_id", "prerequisite_concept_lesson_id"))
                    .where(edges.c.concept_lesson_id.in_(in_course))):
        chapter, skill = place[row["concept_lesson_id"]]
        rests_on = place.get(row["prerequisite_concept_lesson_id"])
        if rests_on is None:
            links_outside.append(f"{chapter} {skill}")
            continue
        links.append({
            "chapter": chapter,
            "skill": skill,
            "rests_on_chapter": rests_on[0],
            "rests_on_skill": rests_on[1],
            **_going(PrerequisiteLink, row),
        })
    links.sort(key=lambda link: (link["chapter"], link["skill"], link["rests_on_chapter"], link["rests_on_skill"]))

    bank = Question.__table__
    found = rows(
        select(*_columns(
            Question, "id", "concept_lesson_id", "repeat_of_id", "approval_source", "approved_at", "sent_back_at",
        ))
        .where(bank.c.concept_lesson_id.in_(in_course), bank.c.origin == "BANK")
    )
    question_code = {row["id"]: row["code"] for row in found}
    questions = []
    for row in found:
        chapter, skill = place[row["concept_lesson_id"]]
        questions.append({
            "chapter": chapter,
            "skill": skill,
            **_going(Question, row),
            "needs_a_person": needs_a_person(SimpleNamespace(**_going(Question, row))),
            # repeat_of is empty when the question it repeats is not in the file.
            "is_repeat": row["repeat_of_id"] is not None,
            "repeat_of": question_code.get(row["repeat_of_id"]),
            "approval": _approval(row),
            "sent_back_at": _utc(row["sent_back_at"]),
        })
    questions.sort(key=lambda q: q["code"])

    made_for_papers = connection.execute(
        select(func.count()).select_from(bank).where(bank.c.concept_lesson_id.in_(in_course), bank.c.origin != "BANK")
    ).scalar()

    content = {
        "format": FORMAT,
        "course": {
            "board": board,
            "class_level": class_level,
            "subject": subject["code"],
            "edition": edition,
            **_going(BoardCourse, course),
        },
        "chapters": [
            {
                **_going(Chapter, chapter),
                "skills": [
                    {
                        **_going(ConceptLesson, skill),
                        "reviewed_notes": sorted(notes.get(skill["id"], []), key=lambda note: note["tag_key"]),
                    }
                    for skill in skills
                    if skill["chapter_id"] == chapter["id"]
                ],
            }
            for chapter in chapters
        ],
        "links": links,
        "questions": questions,
    }
    return content, {"made_for_papers": made_for_papers, "links_outside": sorted(links_outside)}


# --- the report ----------------------------------------------------------------


def _texts(thing):
    if isinstance(thing, str):
        yield thing
    elif isinstance(thing, dict):
        for value in thing.values():
            yield from _texts(value)
    elif isinstance(thing, list):
        for value in thing:
            yield from _texts(value)


def report(content: dict, left_out: dict) -> list[str]:
    course, questions = content["course"], content["questions"]
    lines = [
        f"{course['board']} Class {course['class_level']} {course['display_name']}, {course['edition']['label']}",
        "",
        "Chapter  Skills  Questions  Approved  Sent back  Repeats  Need a person  Title",
    ]

    def counts(these) -> tuple[int, ...]:
        return (
            len(these),
            sum(q["status"] in approvals.APPROVED_STATUSES for q in these),
            sum(q["sent_back_at"] is not None for q in these),
            sum(q["is_repeat"] for q in these),
            sum(q["needs_a_person"] for q in these),
        )

    def line(name: str, skills: int, these, title: str) -> str:
        cells = zip((6, 9, 8, 9, 7, 13), (skills, *counts(these)), strict=True)
        return "  ".join([name.ljust(7), *(str(value).rjust(width) for width, value in cells), title]).rstrip()

    for chapter in content["chapters"]:
        these = [q for q in questions if q["chapter"] == chapter["code"]]
        lines.append(line(chapter["code"], len(chapter["skills"]), these, chapter["title"]))
    lines.append(line("All", sum(len(c["skills"]) for c in content["chapters"]), questions, ""))

    def tally(title: str, values) -> None:
        lines.extend(["", title])
        found = sorted(Counter(values).items(), key=lambda pair: (-pair[1], pair[0]))
        lines.extend([f"  {count:>6}  {name}" for name, count in found] or ["       0"])

    tally("Status", (q["status"] for q in questions))
    tally("Kind", (q["question_type"] for q in questions))
    # Only the approvals in force: a question sent back keeps the record of its old one.
    tally("Approved by", (q["approval"]["by"] for q in questions if q["status"] in approvals.APPROVED_STATUSES))
    linked = {(link["chapter"], link["skill"]) for link in content["links"]}
    notes = sum(len(skill["reviewed_notes"]) for chapter in content["chapters"] for skill in chapter["skills"])
    lines.extend(["", f"Links between skills: {len(content['links'])}, for {len(linked)} skills. Reviewed notes: {notes}."])

    lines.extend(["", "Left out"])
    lines.append(f"  {left_out['made_for_papers']:>6}  questions made for one school's paper")
    outside = left_out["links_outside"]
    lines.append(f"  {len(outside):>6}  links to a skill outside this course" + (f": {_some(outside)}" if outside else ""))
    look = [q["code"] for q in questions if any(_WORTH_A_LOOK.search(value) for value in _texts(q))]
    look += [c["code"] for c in content["chapters"] if any(_WORTH_A_LOOK.search(value) for value in _texts(c))]
    lines.extend(["", f"With an email address, a link or a computer's folder in the words: {len(look)}"
                      + (f". Look at these before loading: {_some(look)}" if look else "")])
    return lines


def _some(codes: list[str], most: int = 10) -> str:
    more = len(codes) - most
    return ", ".join(codes[:most]) + (f" and {more} more" if more > 0 else "")


# --- the file ------------------------------------------------------------------


def as_bytes(content: dict) -> bytes:
    """The same content is always the same bytes: sorted, and no time of day."""
    return (json.dumps(content, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")


def write_file(content: dict, folder: Path) -> tuple[Path, str]:
    """(the file, its fingerprint). Written under another name first, so a run
    that stops halfway never leaves half a file that looks whole."""
    inside = next((parent for parent in (folder, *folder.parents) if (parent / ".git").exists()), None)
    if inside is not None:
        raise Refusal(f"{folder} is inside a Git folder, and the questions must never go to GitHub. Nothing was written.")
    data = as_bytes(content)
    fingerprint = hashlib.sha256(data).hexdigest()
    course = content["course"]
    name = f"{course['board']}_class_{course['class_level']}_{course['subject']}_{fingerprint[:12]}.json".lower()
    folder.mkdir(parents=True, exist_ok=True)
    path, half = folder / name, folder / f"{name}.part"
    half.write_bytes(data)
    if hashlib.sha256(half.read_bytes()).hexdigest() != fingerprint:
        half.unlink()
        raise Refusal("The file did not read back as it was written. Nothing was kept; please run this again.")
    half.replace(path)
    (folder / f"{name}.sha256").write_bytes(f"{fingerprint}  {name}\n".encode())
    return path, fingerprint


# --- the person at the keyboard --------------------------------------------------


def address_from(typed: str):
    """The address as SQLAlchemy wants it. Never repeats what was typed."""
    typed = typed.strip().strip("\"'")
    if not typed.startswith(("postgresql://", "postgres://")):
        raise Refusal(
            "That is not a database address: it starts with postgresql://. If nothing seemed to paste, paste with a "
            "right click, or see the top of this script for another way."
        )
    try:
        url = make_url("postgresql+psycopg2://" + typed.split("://", 1)[1])
    except (SQLAlchemyError, ValueError):
        raise Refusal("That database address can't be read. Copy it again, all of it.") from None
    if not url.host or not url.database:
        raise Refusal("That database address is not whole. Copy it again, all of it.")
    if url.host.startswith("dpg-") and "." not in url.host:
        raise Refusal("That is Render's Internal address. Copy the External Database URL, just below it.")
    return url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--board", default="CBSE", help="CBSE or CISCE (shown as ICSE).")
    parser.add_argument("--class-level", default="5")
    args = parser.parse_args(argv)

    try:
        typed = os.environ.get(ADDRESS_VARIABLE) or getpass.getpass(
            "Paste the school database's External address, then press Enter (nothing will show): "
        )
        engine = create_engine(
            address_from(typed), poolclass=NullPool, hide_parameters=True, connect_args={"connect_timeout": 20}
        )
        print("Reading. This changes nothing.")
        try:
            with reading_only(engine) as connection:
                content, left_out = read_course(connection, args.board.upper(), args.class_level)
        except SQLAlchemyError as problem:
            # Never the error itself: it names the server and the account.
            raise Refusal(
                "The database could not be read, so nothing was exported. Check that the address is the External one "
                "and whole, that this computer is on the database's list of allowed addresses in Render, and that the "
                f"internet is up. ({type(problem).__name__})"
            ) from None
        print()
        print("\n".join(report(content, left_out)))
        print()
        if input(f"Type YES to write the file into {CONTENT_FOLDER}: ").strip() != "YES":
            print("Nothing was written.")
            return 1
        path, fingerprint = write_file(content, CONTENT_FOLDER)
    except Refusal as why:
        print(why)
        return 1
    print(f"Written: {path}")
    print(f"Size: {path.stat().st_size:,} bytes. Fingerprint: {fingerprint}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
