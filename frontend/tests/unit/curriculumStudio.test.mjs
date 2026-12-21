// Curriculum Studio (#212): counts, planned dates, and where a calendar entry stands today.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  countOf,
  formatPlannedDay,
  mapTiming,
  publishChapterNotice,
  recheckNotice,
  repeatsNotice,
} from "../../.test-build/lib/curriculumStudio.mjs";

describe("curriculum studio helpers", () => {
  test("counts read as words", () => {
    assert.equal(countOf(1, "lesson"), "1 lesson");
    assert.equal(countOf(15, "lesson"), "15 lessons");
    assert.equal(countOf(7500, "question"), "7,500 questions");
    assert.equal(countOf(2, "entry", "entries"), "2 entries");
  });

  test("planned days, as the local calendar day", () => {
    assert.equal(formatPlannedDay(null), null);
    assert.equal(formatPlannedDay("2026-09-14"), "14 Sep 2026");
    assert.equal(formatPlannedDay("soon"), "soon");
  });

  test("where an entry stands", () => {
    const today = "2026-10-29";
    assert.equal(mapTiming({ plannedStartDate: null, plannedEndDate: null }, today), "undated");
    assert.equal(mapTiming({ plannedStartDate: null, plannedEndDate: "2026-11-30" }, today), "undated");
    assert.equal(mapTiming({ plannedStartDate: "2026-11-02", plannedEndDate: null }, today), "upcoming");
    assert.equal(mapTiming({ plannedStartDate: "2026-10-01", plannedEndDate: "2026-10-28" }, today), "finished");
    assert.equal(mapTiming({ plannedStartDate: "2026-10-01", plannedEndDate: "2026-10-29" }, today), "running");
    assert.equal(mapTiming({ plannedStartDate: "2026-10-29", plannedEndDate: null }, today), "running");
  });

  // Phase 6 rehearsal, F2: each of these three actions says what it did.
  test("Publish Chapter says what it published, and what stays in Draft", () => {
    assert.equal(publishChapterNotice(2, 5, 0), "Chapter published, with 2 skills and 5 practice sets.");
    assert.equal(publishChapterNotice(1, 0, 0), "Chapter published, with 1 skill.");
    assert.equal(publishChapterNotice(0, 1, 0), "Chapter published, with 1 practice set.");
    assert.equal(publishChapterNotice(0, 0, 0), "Chapter published. Its skills and practice sets were already live.");
    assert.equal(
      publishChapterNotice(0, 0, 2),
      "Chapter published. 2 practice sets stay in Draft until every question in them is approved.",
    );
    assert.equal(
      publishChapterNotice(1, 1, 1),
      "Chapter published, with 1 skill and 1 practice set. 1 practice set stays in Draft until every question in it is approved.",
    );
    assert.equal(
      publishChapterNotice(1, 0, 2),
      "Chapter published, with 1 skill. 2 practice sets stay in Draft until every question in them is approved.",
    );
  });

  test("Re-run Checks and Check Again say what they found", () => {
    assert.equal(recheckNotice(3, 0), "Checked 3 questions again: none flagged.");
    assert.equal(recheckNotice(1, 1), "Checked 1 question again: 1 flagged for a look.");
    assert.equal(repeatsNotice(0), "Checked just now: no repeats found.");
    assert.equal(repeatsNotice(1), "Checked just now: 1 repeat found.");
    assert.equal(repeatsNotice(12), "Checked just now: 12 repeats found.");
  });
});
