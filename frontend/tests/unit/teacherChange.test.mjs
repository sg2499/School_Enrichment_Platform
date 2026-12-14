/**
 * lib/teacherChange.ts -- the dates and sentences of School Setup's
 * change-teacher dialog (#276, #278, Phase 4 Batch 1, 7 Dec 2026).
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  backdateWarning,
  classLabel,
  dateProblem,
  formatDay,
  isBackdated,
  latestOf,
  todayInIndia,
  waitingSentences,
} from "../../.test-build/lib/teacherChange.mjs";

describe("todayInIndia", () => {
  test("01:00 in India is already the next day, though UTC is still on the last one", () => {
    assert.equal(todayInIndia(new Date("2026-12-07T19:30:00Z")), "2026-12-08");
  });
  test("late evening in India is still the same day", () => {
    assert.equal(todayInIndia(new Date("2026-12-07T18:00:00Z")), "2026-12-07");
  });
});

describe("dates", () => {
  test("written as on every Krama screen", () => {
    assert.equal(formatDay("2026-06-01"), "1 Jun 2026");
    assert.equal(formatDay("2026-12-07"), "7 Dec 2026");
  });
  test("a change can't be earlier than the latest class start", () => {
    assert.equal(latestOf(["2026-04-01", "2026-06-15", null]), "2026-06-15");
    assert.equal(latestOf([null, undefined]), null);
  });
  test("future dates, dates before the earliest, and blanks are refused in words", () => {
    const today = "2026-12-07";
    assert.equal(dateProblem("2026-12-07", { today, earliest: "2026-04-01" }), null);
    assert.match(dateProblem("2026-12-08", { today, earliest: null }), /can't be in the future/);
    assert.equal(dateProblem("2026-03-31", { today, earliest: "2026-04-01" }), "This date can't be before 1 Apr 2026.");
    assert.equal(dateProblem("", { today, earliest: null }), "Choose a date.");
  });
  test("only a date before today is backdated", () => {
    assert.equal(isBackdated("2026-12-06", "2026-12-07"), true);
    assert.equal(isBackdated("2026-12-07", "2026-12-07"), false);
  });
});

describe("backdateWarning", () => {
  const base = { date: "2026-11-01", label: "5A Mathematics", from: "Meera Kapoor", to: "Rohit Menon" };
  test("a transfer names both teachers and the date (#277, R4-3)", () => {
    assert.equal(
      backdateWarning("transfer", base),
      "This counts from 1 Nov 2026: Meera Kapoor keeps sight of what they set themselves, and of what was set in 5A Mathematics while they taught it before that day, but can't change any of it. Rohit Menon sees and marks everything set in 5A Mathematics this school year.",
    );
  });
  test("an end says the teacher can no longer set or mark work, and what they keep (R4-3)", () => {
    assert.equal(
      backdateWarning("end", base),
      "This counts from 1 Nov 2026: Meera Kapoor can no longer set or mark work in 5A Mathematics. They keep sight of what they set themselves, and of what was set in it while they taught it before that day, but can't change any of it.",
    );
  });
  test("neither line promises the outgoing teacher loses sight of work they set (R4-3)", () => {
    // A teacher always reads what they set themselves, with no date
    // (practice_access_service.can_read_assignment, mock_results_service).
    for (const kind of ["end", "transfer"]) {
      const line = backdateWarning(kind, base);
      assert.match(line, /what they set themselves/);
      assert.doesNotMatch(line, /no longer be .*to see|keeps sight of only/);
    }
  });
  test("Change Several reads right for several classes and several teachers (R4-3)", () => {
    const several = { date: "2026-11-01", label: "these 3 classes", from: null, to: "Rohit Menon", many: true };
    assert.equal(
      backdateWarning("end", several),
      "This counts from 1 Nov 2026: each class's current teacher can no longer set or mark work in these 3 classes. They keep sight of what they set themselves, and of what was set in them while they taught them before that day, but can't change any of it.",
    );
    assert.equal(
      backdateWarning("transfer", { ...several, from: "Meera Kapoor" }),
      "This counts from 1 Nov 2026: Meera Kapoor keeps sight of what they set themselves, and of what was set in these 3 classes while they taught them before that day, but can't change any of it. Rohit Menon sees and marks everything set in these 3 classes this school year.",
    );
  });
  test("an assign says what it changes", () => {
    assert.equal(
      backdateWarning("assign", base),
      "This counts from 1 Nov 2026: Rohit Menon is recorded as teaching 5A Mathematics from that day.",
    );
  });
});

describe("waitingSentences", () => {
  const lines = [
    { label: "5A Mathematics", teacherName: "Meera Kapoor", waitingPractice: 3, waitingPapers: 1 },
    { label: "5B Mathematics", teacherName: "Meera Kapoor", waitingPractice: 0, waitingPapers: 0 },
    { label: "7A Mathematics", teacherName: "Meera Kapoor", waitingPractice: 1, waitingPapers: 0 },
  ];
  test("on a change, the new teacher marks what is waiting (#277)", () => {
    assert.deepEqual(waitingSentences(lines, { kind: "transfer", to: "Rohit Menon" }), [
      "In 5A Mathematics, 3 practice attempts and 1 mock paper are still waiting for marks. Rohit Menon marks them after the change.",
      "In 7A Mathematics, 1 practice attempt is still waiting for marks. Rohit Menon marks it after the change.",
    ]);
    // Before a teacher is chosen.
    assert.match(waitingSentences(lines, { kind: "transfer" })[0], /The new teacher marks them after the change\.$/);
  });
  test("on an end, the next teacher assigned marks it", () => {
    assert.match(waitingSentences(lines, { kind: "end" })[1], /The next teacher you assign marks it\. Until then, it is on Unassigned Marking\.$/);
  });
  test("no sentence asks the old teacher to hurry", () => {
    for (const s of waitingSentences(lines, { kind: "transfer", to: "Rohit Menon" })) assert.doesNotMatch(s, /before the change/);
  });
  test("nothing waiting says nothing", () => {
    assert.deepEqual(waitingSentences([]), []);
  });
});

test("classLabel", () => {
  assert.equal(classLabel("5", "A", "Mathematics"), "5A Mathematics");
});
