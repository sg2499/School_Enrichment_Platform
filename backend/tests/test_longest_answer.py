"""The longest practice answer (NEW-B2C-34, 26 Dec 2026).

Marking a typed answer takes longer the longer it is, and the time grows with
the square of its length: 2,000 letters take under a tenth of a second,
16,000 took five to eleven. A mock paper already stopped at 2,000; practice
took anything. Both now keep one limit.
"""

import re
from pathlib import Path

from app.models import AttemptAnswer
from app.services import learning_service, mock_sitting_service
from tests.test_learning import _CHAPTER_NUM, _login
from tests.test_method_marks import _CH, _q, _setup
from tests.test_practice_tracker import _target

_CHAPTER_NUM["LA1"] = _CH["LA1"] = 251
LIMIT = learning_service.ANSWER_MAX_CHARS
SCREEN = Path(__file__).resolve().parents[2] / "frontend"


def test_an_answer_of_the_longest_length_is_saved_and_one_letter_more_is_not(client, db_session):
    _school, _teacher, student, assignment = _setup(db_session, "LA1")
    headers = _login(client, student.user.email)
    target = _target(db_session, assignment, student)
    attempt = client.post("/api/learning/attempts", json={"assignmentTargetId": target.id}, headers=headers).json()
    url = f"/api/learning/attempts/{attempt['id']}/answers"
    q1, q3 = _q(db_session, "LA1-Q1"), _q(db_session, "LA1-Q3")

    def saved(question):
        db_session.expire_all()
        row = db_session.query(AttemptAnswer).filter_by(attempt_id=attempt["id"], question_id=question.id).first()
        return row.response_text if row else None

    longest = "1" * LIMIT
    assert client.put(url, json={"questionId": q1.id, "responseText": longest}, headers=headers).status_code == 200
    assert saved(q1) == longest

    # Refused, in words a child can use, and the answer already saved stays.
    for too_long in ("2" * (LIMIT + 1), "2" * 16_000):
        refused = client.put(url, json={"questionId": q1.id, "responseText": too_long}, headers=headers)
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["message"] == f"An answer can be up to {LIMIT} characters."
        assert saved(q1) == longest

    # And nothing is stored for a question not answered yet.
    client.put(url, json={"questionId": q3.id, "responseText": "3" * (LIMIT + 1)}, headers=headers)
    assert saved(q3) is None


def test_practice_and_mock_papers_keep_one_limit():
    assert mock_sitting_service.MAX_RESPONSE == learning_service.ANSWER_MAX_CHARS == 2000


def test_the_boxes_on_screen_stop_where_the_server_does():
    """The box stops taking letters at the limit, so a child never writes an
    answer the server then refuses. Two numbers in two languages: this is
    what keeps them the same."""
    lib = (SCREEN / "lib" / "studentPractice.ts").read_text(encoding="utf-8")
    boxes = (SCREEN / "components" / "practice" / "AnswerInput.tsx").read_text(encoding="utf-8")
    [answer] = re.findall(r"^export const ANSWER_MAX = (\d+);", lib, re.MULTILINE)
    [working] = re.findall(r"^const WORKING_MAX = (\d+);", boxes, re.MULTILINE)
    assert int(answer) == learning_service.ANSWER_MAX_CHARS
    assert int(working) == learning_service.WORKING_MAX_CHARS

    # Every box a child types an answer in has it: three single boxes, the
    # boxes of an answer in parts, and the working.
    typed = re.findall(r'<textarea\b[^§]*?/>|<input\s+type="text"[^§]*?/>', boxes)
    assert len(typed) == 5
    limits = sorted(re.search(r"maxLength=\{([^}]+)\}", box).group(1) for box in typed)
    assert limits == ["ANSWER_MAX", "ANSWER_MAX", "ANSWER_MAX", "WORKING_MAX", "longestPart(count)"]
