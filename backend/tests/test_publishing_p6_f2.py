"""Phase 6 rehearsal, F2 (21 Dec 2026): publishing content in Curriculum Studio.

- Finding B: Publish Chapter set the chapter to Published and nothing else --
  CH04 went live with its only skill still in review and no practice set
  published. It now releases the chapter's content as Approve and Publish
  does, without approving any question.
- Finding A: a skill could be published with no approved question at all.
- The bulk chapter move is Send to Review only.
"""
import json

from app.models import AuditLog, Chapter, ConceptLesson, LearningActivity, LearningActivityQuestion, Question
from app.services import learning_service
from tests import test_learning as tl
from tests.test_curriculum_admin import _login, _make_super_admin
from tests.test_set_demotion_a019 import _give_to_a_class

tl._CHAPTER_NUM["p6f2a"] = 81
tl._CHAPTER_NUM["p6f2b"] = 82
tl._CHAPTER_NUM["p6f2c"] = 83
tl._CHAPTER_NUM["p6f2d"] = 84
tl._CHAPTER_NUM["p6f2e"] = 85


def _in_review(db, suffix, n_skills=1):
    """A chapter and its skills in Review, as Publish Chapter finds them."""
    chapter, skills = tl._make_chapter_with_skills(db, suffix, n_skills=n_skills)
    chapter.status = "REVIEW"
    for skill in skills:
        skill.status = "REVIEW"
    db.commit()
    return chapter, skills


def _question(db, skill, code, set_code, status):
    q = tl._add_question(db, skill, code, assignment_code=set_code)
    q.status = status
    db.commit()
    return q


def _links(db, activity_id):
    return db.query(LearningActivityQuestion).filter_by(learning_activity_id=activity_id).count()


def _sets(db, chapter):
    return {a.source_assignment_code: a for a in db.query(LearningActivity).filter_by(chapter_id=chapter.id).all()}


def test_publish_chapter_publishes_its_skills_and_ready_sets_and_approves_nothing(client, db_session):
    db = db_session
    chapter, (skill,) = _in_review(db, "p6f2a")
    ready_set, waiting_set = tl._ac("p6f2a", "P01"), tl._ac("p6f2a", "P02")
    approved = _question(db, skill, "P6F2A-P01-01", ready_set, "APPROVED")
    draft = _question(db, skill, "P6F2A-P02-01", waiting_set, "DRAFT")
    # A Draft set made earlier by hand, holding only the approved question:
    # the release must publish it (activitiesPublished counts it), not rely on
    # the generator having made something.
    by_hand = LearningActivity(
        chapter_id=chapter.id, concept_lesson_id=skill.id, activity_type="CORE_PRACTICE",
        title="By hand", sequence=1, status="DRAFT", source_assignment_code=ready_set,
    )
    db.add(by_hand)
    db.flush()
    db.add(LearningActivityQuestion(learning_activity_id=by_hand.id, question_id=approved.id, sequence=1))
    db.commit()
    _make_super_admin(db, "sa-p6f2a@example.com")
    csrf = _login(client, "sa-p6f2a@example.com")

    response = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "PUBLISHED"}, headers=csrf)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "PUBLISHED"
    assert body["lessonsPublished"] == 1
    assert body["activitiesPublished"] >= 1
    db.expire_all()
    assert db.get(ConceptLesson, skill.id).status == "PUBLISHED"
    assert db.get(LearningActivity, by_hand.id).status == "PUBLISHED"
    # Nothing was approved: the Draft question is still a Draft, and the set
    # holding it was not published.
    assert db.get(Question, draft.id).status == "DRAFT"
    assert db.get(Question, approved.id).status == "APPROVED"
    waiting = _sets(db, chapter).get(waiting_set)
    assert waiting is None or waiting.status == "DRAFT"

    [released] = [
        json.loads(r.event_data_json)
        for r in db.query(AuditLog).filter_by(event_type="curriculum.chapter.content_released").all()
        if json.loads(r.event_data_json)["chapterId"] == chapter.id
    ]
    assert released["via"] == "publish-chapter"
    assert released["lessonsPublished"] == 1
    assert released["activitiesPublished"] == body["activitiesPublished"]


def test_publish_chapter_leaves_a_set_already_given_to_a_class_as_it_was(client, db_session):
    db = db_session
    chapter, (skill,) = _in_review(db, "p6f2b")
    set_code = tl._ac("p6f2b", "P01")
    _question(db, skill, "P6F2B-P01-01", set_code, "APPROVED")
    [given] = learning_service.generate_activities_for_chapter(db, chapter, created_by_user_id=None)
    tl._publish(db, given)
    _give_to_a_class(db, given, "p6f2b", "5")
    # A question approved later, in the same group: the generator would add it
    # to an open set, but never to one a class has.
    _question(db, skill, "P6F2B-P01-02", set_code, "APPROVED")
    before = _links(db, given.id)
    _make_super_admin(db, "sa-p6f2b@example.com")
    csrf = _login(client, "sa-p6f2b@example.com")

    response = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "PUBLISHED"}, headers=csrf)

    assert response.status_code == 200, response.text
    db.expire_all()
    assert db.get(LearningActivity, given.id).status == "PUBLISHED"
    assert _links(db, given.id) == before


def test_publish_chapter_puts_no_draft_question_into_a_published_set_nobody_has(client, db_session):
    """The way Publish Chapter is pressed on a chapter that was live before:
    Archive, Restore to Draft, Send to Review, Publish. Its published set,
    not given to any class, meets a Draft question in its group: the
    generator's top-up takes only approved questions into a published set
    (A-001), and this route approves nothing."""
    db = db_session
    chapter, (skill,) = _in_review(db, "p6f2e")
    set_code = tl._ac("p6f2e", "P01")
    approved = _question(db, skill, "P6F2E-P01-01", set_code, "APPROVED")
    [live] = learning_service.generate_activities_for_chapter(db, chapter, created_by_user_id=None)
    tl._publish(db, live)
    draft = _question(db, skill, "P6F2E-P01-02", set_code, "DRAFT")
    _make_super_admin(db, "sa-p6f2e@example.com")
    csrf = _login(client, "sa-p6f2e@example.com")

    response = client.patch(f"/api/curriculum-admin/chapters/{chapter.id}/status", json={"status": "PUBLISHED"}, headers=csrf)

    assert response.status_code == 200, response.text
    db.expire_all()
    held = {qid for (qid,) in db.query(LearningActivityQuestion.question_id).filter_by(learning_activity_id=live.id)}
    assert held == {approved.id}
    assert db.get(Question, draft.id).status == "DRAFT"
    assert db.get(LearningActivity, live.id).status == "PUBLISHED"


def test_a_skill_with_no_approved_question_cannot_be_published(client, db_session):
    db = db_session
    _chapter, (none_ready, one_ready) = _in_review(db, "p6f2c", n_skills=2)
    for i in range(1, 4):
        _question(db, none_ready, f"P6F2C-1-{i}", tl._ac("p6f2c", "P01"), "SME_REVIEW")
    _question(db, one_ready, "P6F2C-2-1", tl._ac("p6f2c", "P02"), "APPROVED")
    for i in range(2, 4):
        _question(db, one_ready, f"P6F2C-2-{i}", tl._ac("p6f2c", "P02"), "DRAFT")
    _make_super_admin(db, "sa-p6f2c@example.com")
    csrf = _login(client, "sa-p6f2c@example.com")

    refused = client.patch(f"/api/curriculum-admin/concept-lessons/{none_ready.id}/status", json={"status": "PUBLISHED"}, headers=csrf)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "LESSON_NOT_READY"
    assert refused.json()["detail"]["message"] == (
        "This skill has no approved questions yet, so it can't be published. Approve at least one of its questions first."
    )
    db.expire_all()
    assert db.get(ConceptLesson, none_ready.id).status == "REVIEW"

    # One of three approved is enough: the release rule.
    allowed = client.patch(f"/api/curriculum-admin/concept-lessons/{one_ready.id}/status", json={"status": "PUBLISHED"}, headers=csrf)
    assert allowed.status_code == 200
    assert allowed.json()["status"] == "PUBLISHED"


def test_bulk_chapter_status_is_send_to_review_only(client, db_session):
    db = db_session
    in_review, (skill,) = _in_review(db, "p6f2d")
    _question(db, skill, "P6F2D-P01-01", tl._ac("p6f2d", "P01"), "APPROVED")
    _make_super_admin(db, "sa-p6f2d@example.com")
    csrf = _login(client, "sa-p6f2d@example.com")

    for status in ("PUBLISHED", "ARCHIVED", "DRAFT", "published"):
        response = client.post(
            "/api/curriculum-admin/chapters/bulk-status", json={"chapterIds": [in_review.id], "status": status}, headers=csrf
        )
        assert response.status_code == 400, status
        assert response.json()["detail"]["code"] == "BULK_STATUS_NOT_ALLOWED"
    # Without chapterIds too: nothing anywhere moves.
    everything = client.post("/api/curriculum-admin/chapters/bulk-status", json={"status": "ARCHIVED"}, headers=csrf)
    assert everything.status_code == 400
    db.expire_all()
    assert db.get(Chapter, in_review.id).status == "REVIEW"
