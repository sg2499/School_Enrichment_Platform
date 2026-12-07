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
  test("a transfer names both teachers and the date", () => {
    assert.equal(
      backdateWarning("transfer", base),
      "This counts from 1 Nov 2026: practice and mock papers set in 5A Mathematics from that day on move to Rohit Menon, and Meera Kapoor keeps only what was set before it.",
    );
  });
  test("an end and an assign say what they change", () => {
    assert.match(backdateWarning("end", base), /no longer be Meera Kapoor's to see/);
    assert.match(backdateWarning("assign", base), /Rohit Menon will see practice set in 5A Mathematics/);
  });
});

describe("waitingSentences", () => {
  test("only classes with something waiting, in words, asking the current teacher", () => {
    assert.deepEqual(
      waitingSentences([
        { label: "5A Mathematics", teacherName: "Meera Kapoor", waitingPractice: 3, waitingPapers: 1 },
        { label: "5B Mathematics", teacherName: "Meera Kapoor", waitingPractice: 0, waitingPapers: 0 },
        { label: "7A Mathematics", teacherName: "Meera Kapoor", waitingPractice: 1, waitingPapers: 0 },
      ]),
      [
        "In 5A Mathematics, 3 practice attempts and 1 mock paper are still waiting for marks. Ask Meera Kapoor to mark them before the change if you can.",
        "In 7A Mathematics, 1 practice attempt is still waiting for marks. Ask Meera Kapoor to mark it before the change if you can.",
      ],
    );
  });
  test("nothing waiting says nothing", () => {
    assert.deepEqual(waitingSentences([]), []);
  });
});

test("classLabel", () => {
  assert.equal(classLabel("5", "A", "Mathematics"), "5A Mathematics");
});
