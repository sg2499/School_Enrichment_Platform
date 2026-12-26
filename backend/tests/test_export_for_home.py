"""The file Krama Home's questions come from (scripts/export_for_home.py).

Three things must hold, whatever is in the database: it can't write there, it
carries nobody's name, and the same questions always give the same file.
"""

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import insert, text
from sqlalchemy.exc import DBAPIError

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
    SubjectGroup,
    User,
)
from app.services import learning_service
from app.services import question_approval_service as approvals
from scripts import export_for_home as home
from tests.conftest import engine

SCRIPT = Path(home.__file__)

# Marks left in every place a person, or somebody's computer, could be read from.
CANARY = "Canary Person"
# A made-up password. Kept out of the addresses below, so the secret scan, which
# is right to stop at a whole address with a password in it, has none to find.
PASSWORD = "canary-secret"
CANARIES = ("canary", "C:\\\\Users", "another product")

# Written out here a second time on purpose. Adding to the script's own list
# is not enough: what leaves this database is decided in two places.
QUESTION_KEYS = {
    "chapter", "skill", "code", "assignment_code", "stage", "difficulty", "competency", "question_type", "stem",
    "option_a", "option_b", "option_c", "option_d", "correct_answer", "accepted_variants", "hint", "explanation",
    "misconception_tag", "marks", "time_seconds", "auto_gradable", "shuffle_options", "response_format",
    "media_required", "status", "quality_status", "quality_flags", "upload_rule", "answer_unit", "unit_rule",
    "allow_unit_conversion", "numeric_tolerance", "decimal_places", "unit_mark", "figure", "needs_a_person",
    "is_repeat", "repeat_of", "approval", "sent_back_at",
}
OTHER_KEYS = {
    "file": {"format", "course", "chapters", "links", "questions"},
    "course": {"board", "class_level", "subject", "edition", "code", "display_name", "status"},
    "edition": {"code", "label"},
    "chapter": {"code", "chapter_no", "title", "sequence", "status", "skills"},
    "skill": {"code", "title", "learning_outcome", "prerequisite_note", "priority_misconception", "sequence",
              "estimated_minutes", "status", "reviewed_notes"},
    "note": {"tag_key", "status", "shown_note", "next_step"},
    "link": {"chapter", "skill", "rests_on_chapter", "rests_on_skill", "minimum_mastery", "rescue_activity_note"},
    "approval": {"by", "route", "at"},
}


class Course:
    """A small course on a board of its own, so no other test's rows are in it."""

    def __init__(self, db, board: str, backwards: bool = False):
        self.db, self.board, self.backwards = db, board, backwards
        self.person = User(email=f"canary-{board}@example.com", full_name=CANARY, role="SUPER_ADMIN", password_hash="x")
        group = db.query(SubjectGroup).first() or SubjectGroup(code="OTHER", display_name="Other")
        self.subject = db.query(Discipline).filter_by(code="MATHEMATICS").first() or Discipline(
            code="MATHEMATICS", display_name="Mathematics", subject_group=group)
        self.level = db.query(ClassLevel).filter_by(code="5").first() or ClassLevel(
            code="5", display_name="Class 5", display_order=5)
        boards = Board(code=board, display_name=f"{board} board")
        self.edition = CurriculumVersion(board=boards, code="2026-27", label="2026-27")
        self.course = BoardCourse(board=boards, class_level=self.level, code="MATHEMATICS", display_name="Mathematics")
        db.add_all([self.person, group, self.subject, self.level, boards, self.edition, self.course])
        db.flush()

        chapters = [self._chapter(1), self._chapter(2)]
        self._add(chapters)
        self.skills = {}
        for chapter in chapters:
            for number in (1, 2):
                self.skills[f"{chapter.code}-S{number}"] = ConceptLesson(
                    chapter_id=chapter.id, code=f"S{number}", title=f"Skill {number}", sequence=number,
                    learning_outcome="Can add.", priority_misconception="Adds the wrong way.")
        self._add(self.skills.values())
        s = self.skills
        self._add([
            PrerequisiteLink(concept_lesson_id=s["CH02-S1"].id, prerequisite_concept_lesson_id=s["CH01-S2"].id,
                             minimum_mastery=70),
            PrerequisiteLink(concept_lesson_id=s["CH01-S2"].id, prerequisite_concept_lesson_id=s["CH01-S1"].id),
        ])
        self._add([
            MisconceptionReview(concept_lesson_id=s["CH01-S1"].id, tag_key="b", status="APPROVED", shown_note="A slip.",
                                next_step="Try a number line.", reviewed_by=CANARY, workbook_sha256="canary"),
            MisconceptionReview(concept_lesson_id=s["CH01-S1"].id, tag_key="a", status="REJECTED", reviewed_by=CANARY),
        ])
        day = datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
        one = self.question("Q001", status="PUBLISHED", approval_source="REVIEW_SCREEN", approved_at=day,
                            approved_by_user_id=self.person.id)
        bulk = self.question("Q002", status="APPROVED", approval_source="BULK", approved_at=day,
                             approved_by_user_id=self.person.id)
        old = self.question("Q003", status="PUBLISHED")
        self._add([
            one, bulk, old,
            self.question("Q004", sent_back_at=day, status="SME_REVIEW", approval_source="BULK", approved_at=day),
            self.question("Q005", question_type="Constructed Response", auto_gradable=False),
        ])
        self._add([self.question("Q006", repeat_of_id=one.id), self.question("Q007", repeat_of_id="gone")])
        self._add([self.question("G001", origin="GENERATED", stem="One school's own paper")])
        db.commit()

    def _chapter(self, number: int) -> Chapter:
        return Chapter(
            board_course_id=self.course.id, discipline_id=self.subject.id, curriculum_version_id=self.edition.id,
            code=f"CH{number:02d}", chapter_no=number, sequence=number, title=f"Chapter {number}", status="PUBLISHED",
            source_reference="Imported from C:\\Users\\canary\\file.xlsx", created_by=self.person.id,
            updated_by=self.person.id)

    def question(self, code: str, **fields) -> Question:
        return Question(**{
            "concept_lesson_id": self.skills["CH01-S1"].id, "code": f"{self.board}-{code}", "question_type": "Numeric Entry",
            "stem": "What is 2 × 3?", "correct_answer": "6", "teacher_note": f"Asked for by {CANARY}",
            "source_alignment": "another product", **fields})

    def _add(self, rows):
        for row in reversed(list(rows)) if self.backwards else rows:
            self.db.add(row)
            self.db.flush()

    def read(self):
        with home.reading_only(engine) as connection:
            return home.read_course(connection, self.board, "5")


@pytest.fixture(scope="module")
def course():
    from tests.conftest import TestingSessionLocal

    session = TestingSessionLocal()
    yield Course(session, "HOMEA")
    session.close()


def by_code(content) -> dict:
    return {q["code"].split("-")[1]: q for q in content["questions"]}


# --- it only reads ---------------------------------------------------------------


def test_the_database_itself_refuses_a_write(course):
    with pytest.raises(DBAPIError) as refused, home.reading_only(engine) as connection:
        connection.execute(insert(Board.__table__).values(id="home-write", code="HOMEWRITE", display_name="x"))
    assert re.search(r"read-?only", str(refused.value).lower())
    # And ordinary work goes on as before afterwards.
    course.db.execute(text("UPDATE boards SET display_name = display_name"))
    course.db.commit()


def test_nothing_is_read_when_the_database_does_not_say_it_is_read_only(course, monkeypatch):
    class Never:
        def __getattr__(self, name):
            return getattr(engine, name)

        def connect(self):
            connection = engine.connect()
            real = connection.execute

            def execute(statement, *rest, **more):
                asked = str(statement)
                if asked in ("SHOW transaction_read_only", "PRAGMA query_only"):
                    return real(text("SELECT 'off'"))
                return real(statement, *rest, **more)

            connection.execute = execute
            return connection

    with pytest.raises(home.Refusal, match="did not agree"), home.reading_only(Never()):
        pytest.fail("it went on reading")


def test_no_table_that_holds_people_is_asked(course):
    from sqlalchemy import event

    asked = []

    def note(_conn, _cursor, statement, *_rest):
        asked.append(statement.lower())

    event.listen(engine, "before_cursor_execute", note)
    try:
        course.read()
    finally:
        event.remove(engine, "before_cursor_execute", note)
    tables = {name for statement in asked for name in re.findall(r"\b(?:from|join)\s+([a-z_]+)", statement)}
    assert tables == {
        "boards", "class_levels", "disciplines", "curriculum_versions", "board_courses", "chapters",
        "concept_lessons", "prerequisite_links", "misconception_reviews", "questions",
    }
    # A person's column is never even asked for.
    assert not [s for s in asked if re.search(r"reviewed_by|created_by|updated_by|by_user_id|teacher_note", s)]


# --- it carries nobody's name ------------------------------------------------------


def test_every_column_is_decided_and_none_twice():
    for model, goes in home.GOES.items():
        columns = {column.name for column in model.__table__.columns}
        stays = set(home.STAYS[model])
        assert set(goes) | stays == columns, f"{model.__tablename__}: decide whether the new column may go"
        assert not set(goes) & stays, model.__tablename__
    assert set(home.GOES) == set(home.STAYS)


def test_only_these_things_are_in_the_file(course):
    content, _left_out = course.read()

    def same(things, name):
        for thing in things:
            assert set(thing) == OTHER_KEYS[name], name

    same([content], "file")
    same([content["course"]], "course")
    same([content["course"]["edition"]], "edition")
    same(content["chapters"], "chapter")
    skills = [skill for chapter in content["chapters"] for skill in chapter["skills"]]
    same(skills, "skill")
    same([note for skill in skills for note in skill["reviewed_notes"]], "note")
    same(content["links"], "link")
    same([q["approval"] for q in content["questions"] if q["approval"]], "approval")
    assert content["questions"]
    assert all(set(q) == QUESTION_KEYS for q in content["questions"])


def test_no_name_no_id_and_no_place_on_a_computer_is_in_the_file(course):
    words = home.as_bytes(course.read()[0]).decode()
    assert [canary for canary in CANARIES if canary.lower() in words.lower()] == []
    assert course.person.id not in words
    assert re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-", words) is None
    assert "One school's own paper" not in words


# --- what it says is true -----------------------------------------------------------


def test_how_each_question_was_approved_by_the_route_not_the_user(course):
    q = by_code(course.read()[0])
    at = "2026-11-27T09:30:00+00:00"
    assert q["Q001"]["approval"] == {"by": "a person", "route": "REVIEW_SCREEN", "at": at}
    # Somebody pressed the button, so a user is recorded. Nobody read it.
    assert q["Q002"]["approval"] == {"by": "the quality checks", "route": "BULK", "at": at}
    assert q["Q003"]["approval"] == {"by": "not recorded", "route": None, "at": None}
    assert q["Q005"]["approval"] is None
    assert q["Q004"]["status"] == "SME_REVIEW"
    assert q["Q004"]["sent_back_at"] == at
    assert q["Q004"]["approval"]["by"] == "the quality checks"


def test_every_route_has_words_and_a_new_one_stops_the_export():
    assert set(home.APPROVED_BY) == approvals.SOURCES
    row = {"code": "X", "status": "APPROVED", "approval_source": "A_NEW_WAY", "approved_at": None}
    with pytest.raises(home.Refusal, match="doesn't know"):
        home._approval(row)


def test_times_are_written_one_way():
    ist = timezone(timedelta(hours=5, minutes=30))
    assert home._utc(datetime(2026, 11, 27, 15, 0, 9, 5, tzinfo=ist)) == "2026-11-27T09:30:09+00:00"
    assert home._utc(datetime(2026, 11, 27, 9, 30, 9)) == "2026-11-27T09:30:09+00:00"


def test_repeats_links_notes_and_what_is_left_out(course):
    content, left_out = course.read()
    q = by_code(content)
    assert (q["Q006"]["is_repeat"], q["Q006"]["repeat_of"]) == (True, "HOMEA-Q001")
    assert (q["Q007"]["is_repeat"], q["Q007"]["repeat_of"]) == (True, None)
    assert (q["Q001"]["is_repeat"], q["Q001"]["repeat_of"]) == (False, None)
    assert [(k["chapter"], k["skill"], k["rests_on_chapter"], k["rests_on_skill"], k["minimum_mastery"])
            for k in content["links"]] == [("CH01", "S2", "CH01", "S1", None), ("CH02", "S1", "CH01", "S2", 70)]
    assert [note["tag_key"] for note in content["chapters"][0]["skills"][0]["reviewed_notes"]] == ["a", "b"]
    assert left_out == {"made_for_papers": 1, "links_outside": []}


def test_a_link_to_another_course_is_named_and_left_out(db_session):
    here, there = Course(db_session, "HOMEB"), Course(db_session, "HOMEC")
    db_session.add(PrerequisiteLink(concept_lesson_id=here.skills["CH02-S2"].id,
                                    prerequisite_concept_lesson_id=there.skills["CH01-S1"].id))
    db_session.commit()
    content, left_out = here.read()
    assert left_out["links_outside"] == ["CH02 S2"]
    assert len(content["links"]) == 2
    assert "1  links to a skill outside this course: CH02 S2" in "\n".join(home.report(content, left_out))


def test_needing_a_person_agrees_with_the_marking_itself():
    """Not a second opinion: whatever the marking gives no mark needs a person."""
    types = [*home.MARKED_BY_THE_PLATFORM, "Constructed Response", "Something New", ""]
    for question_type in types:
        for auto in (True, False):
            question = Question(question_type=question_type, auto_gradable=auto, stem="2 + 2?", correct_answer="4", marks=1)
            unmarked = learning_service.grade_answer_detail(question, "4").is_correct is None
            assert home.needs_a_person(question) is unmarked, (question_type, auto)
    # Marked by the platform, but a reviewer said full marks need the drawing.
    drawn = Question(question_type="Numeric Entry", auto_gradable=True, stem="2 + 2?", correct_answer="4", marks=1,
                     upload_rule="REQUIRED")
    assert home.needs_a_person(drawn) is True


def test_a_course_that_is_not_there_or_not_one_thing_is_refused(course, db_session):
    with home.reading_only(engine) as connection, pytest.raises(home.Refusal, match="found 0"):
        home.read_course(connection, "HOMENONE", "5")
    two = Course(db_session, "HOMED")
    later = CurriculumVersion(board_id=two.course.board_id, code="2027-28", label="2027-28")
    db_session.add(later)
    db_session.flush()
    chapter = two._chapter(3)
    chapter.curriculum_version_id = later.id
    db_session.add(chapter)
    db_session.commit()
    with pytest.raises(home.Refusal, match="syllabus edition in this course and found 2"):
        two.read()


# --- the file --------------------------------------------------------------------------


def test_the_same_questions_give_the_same_file_whatever_order_they_came_in(db_session, tmp_path):
    first, second = Course(db_session, "HOMEE"), Course(db_session, "HOMEF", backwards=True)
    one = home.as_bytes(first.read()[0])
    assert home.as_bytes(first.read()[0]) == one
    assert home.as_bytes({"b": 1, "a": {"d": 2, "c": 3}}) == home.as_bytes({"a": {"c": 3, "d": 2}, "b": 1})
    assert home.as_bytes(second.read()[0]).replace(b"HOMEF", b"HOMEE") == one

    path, fingerprint = home.write_file(first.read()[0], tmp_path / "new" / "folder")
    assert path.name == f"homee_class_5_mathematics_{fingerprint[:12]}.json"
    assert path.read_bytes() == one
    assert json.loads(one)["format"] == 1
    assert (path.parent / f"{path.name}.sha256").read_text() == f"{fingerprint}  {path.name}\n"
    assert home.write_file(first.read()[0], path.parent) == (path, fingerprint)
    assert len(list(path.parent.iterdir())) == 2

    # A changed question makes a new file, and the older one stays as it was.
    first.db.query(Question).filter_by(code="HOMEE-Q001").update({"hint": "Count on."})
    first.db.commit()
    changed, _ = home.write_file(first.read()[0], path.parent)
    assert changed != path
    assert path.read_bytes() == one


def test_a_file_that_does_not_read_back_is_not_kept(course, tmp_path, monkeypatch):
    real = Path.write_bytes
    monkeypatch.setattr(Path, "write_bytes", lambda self, data: real(self, data[:-1]))
    with pytest.raises(home.Refusal, match="read back"):
        home.write_file(course.read()[0], tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_questions_never_go_inside_a_git_folder(course, tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(home.Refusal, match="GitHub"):
        home.write_file(course.read()[0], tmp_path / "deep" / "er")
    assert [p.name for p in tmp_path.iterdir()] == [".git"]
    # Where it really writes: beside the project folder, not in it.
    project = SCRIPT.resolve().parents[2]
    assert home.CONTENT_FOLDER == project.parent / "Krama_Home_Content"


# --- the person at the keyboard -----------------------------------------------------------


@pytest.fixture()
def at_the_keyboard(course, monkeypatch, tmp_path):
    """main(), reading the tests' database whatever address is typed."""
    monkeypatch.delenv(home.ADDRESS_VARIABLE, raising=False)
    monkeypatch.setattr(home, "CONTENT_FOLDER", tmp_path)
    monkeypatch.setattr(home, "create_engine", lambda *a, **k: engine)

    def run(answer="YES", address=f"postgresql://someone:{PASSWORD}@a.example.com/home"):
        monkeypatch.setattr(home.getpass, "getpass", lambda prompt: address)
        monkeypatch.setattr("builtins.input", lambda prompt: answer)
        return home.main(["--board", "homea"])

    return run


def test_the_report_comes_first_then_yes_then_the_file(at_the_keyboard, tmp_path, capsys):
    assert at_the_keyboard(answer="yes") == 1
    said = capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []
    assert "Nothing was written." in said
    rows = {line.split()[0]: line.split() for line in said.splitlines() if line.startswith(("CH0", "All"))}
    #                      skills, questions, approved, sent back, repeats, need a person
    assert rows["CH01"][1:7] == ["2", "7", "3", "1", "2", "1"]
    assert rows["CH02"][1:7] == ["2", "0", "0", "0", "0", "0"]
    assert rows["All"][1:7] == ["4", "7", "3", "1", "2", "1"]
    # Three approved, and three ways: the one sent back keeps its old record, but
    # it is not an approval in force, so it is not counted here.
    for line in ("1  a person", "1  the quality checks", "1  not recorded",
                 "1  questions made for one school's paper", "Links between skills: 2, for 2 skills. Reviewed notes: 2."):
        assert line in said, line

    assert at_the_keyboard() == 0
    said = capsys.readouterr().out
    [path] = tmp_path.glob("*.json")
    assert str(path) in said
    assert "canary" not in said.lower()


def test_a_wording_with_an_address_or_a_folder_in_it_is_named(course):
    content, left_out = course.read()
    assert "computer's folder in the words: 0" in home.report(content, left_out)[-1]
    for words in ("ask a@b.com", "see https://x", "C:\\Users\\me\\a.xlsx", "/home/me/a", "www.x.in"):
        content["questions"][0]["hint"] = words
        assert "words: 1. Look at these before loading: HOMEA-Q001" in home.report(content, left_out)[-1], words
    content["questions"][0]["hint"] = "Share 3 @ ₹5 each; ratio a:b; 6/2."
    assert "words: 0" in home.report(content, left_out)[-1]


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("", "starts with postgresql://"),
        ("\x16", "starts with postgresql://"),
        (PASSWORD, "starts with postgresql://"),
        (f"sqlite:///{PASSWORD}.db", "starts with postgresql://"),
        (f"postgresql://u:{PASSWORD}@h.example.com:port/db", "can't be read"),
        (f"postgresql://u:{PASSWORD}@h.example.com", "not whole"),
        (f"postgresql://u:{PASSWORD}@dpg-abc-a/db", "Internal address"),
    ],
)
def test_a_wrong_address_is_explained_and_never_repeated(at_the_keyboard, tmp_path, capsys, typed, said):
    assert at_the_keyboard(address=typed) == 1
    everything = "".join(capsys.readouterr())
    assert said in everything
    assert "canary" not in everything
    assert list(tmp_path.iterdir()) == []


def test_both_ways_of_writing_the_address_are_taken():
    for start in ("postgresql://", "postgres://"):
        url = home.address_from(f' "{start}u:p%40w@dpg-abc-a.singapore-postgres.render.com/db"\n')
        assert (url.drivername, url.password, url.database) == ("postgresql+psycopg2", "p@w", "db")


def test_run_the_way_he_runs_it_a_refused_connection_names_nothing(tmp_path):
    """A clean window: no settings, no secrets. Nothing listens on port 9."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE")}
    address = f"postgresql://canary-user:{PASSWORD}@127.0.0.1:9/canary-base"
    ran = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=SCRIPT.parents[1], env={**keep, home.ADDRESS_VARIABLE: address},
        capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, check=False,
    )
    said = ran.stdout + ran.stderr
    assert ran.returncode == 1, said
    assert "The database could not be read, so nothing was exported." in said
    assert "Traceback" not in said
    assert "canary" not in said
    assert "127.0.0.1" not in said
