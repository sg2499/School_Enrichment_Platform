"""Lists live practice sets that are too small (#239 follow-up, 18 Nov 2026).

Read-only by default. For ICSE Class 5, CBSE Class 7 and ICSE Class 7 it counts,
for every PUBLISHED practice set, the questions really attached to it, and how
many of those are repeats or not approved. It also shows the question count the
set was made with (estimated minutes / 2) so the two can be compared.

    python scripts/check_set_sizes.py                  # report only
    python scripts/check_set_sizes.py --demote         # then asks YES, sets small ones back to DRAFT
    python scripts/check_set_sizes.py --min-set-size 10

Run from backend/ with ENVIRONMENT=development and DATABASE_URL set, as for
publish_courses.py. Nothing but the status of a too-small set, and one audit
row naming what was demoted, is ever written.

A set that has been assigned -- to a class, to one child, or taken up by a
child as their own practice -- is NEVER demoted, however small (A-019,
30 Nov 2026). Demoting it took it out from under the children doing it: a
Draft set is topped up with every question in its group, approved or not,
while they go on being served whatever is linked to it. Such a set is listed as kept,
and why. The rule is `learning_service.set_is_frozen`, shared with the top-up.
"""
import argparse
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

COURSES = [("CISCE", "5"), ("CBSE", "7"), ("CISCE", "7")]
AUDIT_EVENT = "curriculum.sets.demoted_small"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--min-set-size", type=int, default=10)
    parser.add_argument("--demote", action="store_true")
    args = parser.parse_args()

    from sqlalchemy import func

    from app.database import SessionLocal, engine
    from app.models import (Board, BoardCourse, Chapter, ClassLevel, LearningActivity,
                            LearningActivityQuestion, Question)
    from app.services.audit_service import log_audit_event
    from app.services.learning_service import set_is_frozen
    from scripts.apply_answer_units import mask_database_url

    print(f"Target database: {mask_database_url(str(engine.url))}")
    if "sqlite" in str(engine.url):
        print("WARNING: DATABASE_URL is not set (or points at SQLite) -- this is not production.")
    db = SessionLocal()
    try:
        small_ids = []
        described: dict[str, dict] = {}
        for board_code, class_code in COURSES:
            rows = (
                db.query(LearningActivity, Chapter.code)
                .join(Chapter, LearningActivity.chapter_id == Chapter.id)
                .join(BoardCourse, Chapter.board_course_id == BoardCourse.id)
                .join(Board, BoardCourse.board_id == Board.id)
                .join(ClassLevel, BoardCourse.class_level_id == ClassLevel.id)
                .filter(Board.code == board_code, ClassLevel.code == class_code,
                        LearningActivity.status == "PUBLISHED")
                .all()
            )
            ids = [a.id for a, _c in rows]
            stats = defaultdict(lambda: [0, 0, 0])  # rows, repeats, not approved
            for aid, repeat_of, status in (
                db.query(LearningActivityQuestion.learning_activity_id, Question.repeat_of_id, Question.status)
                .join(Question, LearningActivityQuestion.question_id == Question.id)
                .filter(LearningActivityQuestion.learning_activity_id.in_(ids)).all()
            ):
                s = stats[aid]
                s[0] += 1
                s[1] += 1 if repeat_of else 0
                s[2] += 0 if status in ("APPROVED", "PUBLISHED") else 1
            small = [(a, c) for a, c in rows if stats[a.id][0] < args.min_set_size]
            print(f"\n=== {board_code} Class {class_code}: {len(rows)} published sets, "
                  f"{len(small)} with fewer than {args.min_set_size} questions ===")
            print(f"  sets holding a repeat: {sum(1 for a,_c in rows if stats[a.id][1])}, "
                  f"holding a not-approved question: {sum(1 for a,_c in rows if stats[a.id][2])}")
            by_chapter = defaultdict(list)
            for a, c in small:
                by_chapter[c].append(a)
                small_ids.append(a.id)
                described[a.id] = {"id": a.id, "title": a.title, "chapter": c,
                                   "course": f"{board_code} {class_code}", "questions": stats[a.id][0]}
            for code in sorted(by_chapter):
                parts = [f"{a.source_assignment_code or a.title[-12:]}:{stats[a.id][0]}"
                         f"(made {max(a.estimated_minutes // 2, 0)})" for a in by_chapter[code]][:8]
                print(f"  {code}: {len(by_chapter[code])} small  " + "  ".join(parts))
        kept = [i for i in small_ids if set_is_frozen(db, i)]
        to_demote = [i for i in small_ids if i not in set(kept)]
        print(f"\nTotal small published sets: {len(small_ids)}")
        if kept:
            print(f"Kept published because they have been assigned ({len(kept)}) -- these are never demoted:")
            for i in kept:
                d = described[i]
                print(f"  {d['course']} {d['chapter']}  {d['title']}  ({d['questions']} questions)")
        print(f"Would be set back to DRAFT: {len(to_demote)}")
        if args.demote and to_demote:
            if input(f"Set these {len(to_demote)} sets back to DRAFT? Type YES: ").strip() != "YES":
                print("Cancelled; nothing written.")
                return 0
            db.query(LearningActivity).filter(LearningActivity.id.in_(to_demote)).update(
                {LearningActivity.status: "DRAFT"}, synchronize_session=False)
            # In the same commit, so a demotion is never without its record (A-019).
            log_audit_event(db, AUDIT_EVENT, details={
                "via": "check_set_sizes.py", "floor": args.min_set_size,
                "demoted": [described[i] for i in to_demote],
                "keptBecauseAssigned": [described[i] for i in kept],
            })
            db.commit()
            print(f"Done: {len(to_demote)} sets are drafts again.")
        else:
            db.rollback()
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
