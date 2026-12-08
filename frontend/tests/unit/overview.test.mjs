// The overview screens (#224): the wording the Question Bank, Reports,
// Settings and My Classes pages use.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { activityTime, dateRange, difficultyLine, formatCount, lockRange, plural, sharePercent, shortDate, waitingApproval } from "../../.test-build/lib/overview.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const source = (path) => readFileSync(resolve(ROOT, path), "utf8");

describe("numbers", () => {
  test("plural", () => {
    assert.equal(plural(1, "skill"), "1 skill");
    assert.equal(plural(0, "skill"), "0 skills");
    assert.equal(plural(2, "class", "classes"), "2 classes");
  });
  test("a share is a whole percent and never divides by nothing", () => {
    assert.equal(sharePercent(1, 2), "50%");
    assert.equal(sharePercent(0, 0), "—");
    assert.equal(sharePercent(2, 3), "66%"); // rounded down, like every other percentage
    assert.equal(sharePercent(6, 9), "66%");
  });
  test("waiting for approval never goes below zero", () => {
    assert.equal(waitingApproval(10, 4), 6);
    assert.equal(waitingApproval(3, 5), 0);
  });
});

describe("dates", () => {
  test("a short date from an ISO date or timestamp", () => {
    assert.equal(shortDate("2026-11-05"), "5 Nov");
    assert.equal(shortDate("2026-01-31T10:00:00Z"), "31 Jan");
    assert.equal(shortDate(null), "");
    assert.equal(shortDate("soon"), "");
  });
  test("a range says what is missing", () => {
    assert.equal(dateRange("2026-10-05", "2026-10-19"), "5 Oct – 19 Oct");
    assert.equal(dateRange("2026-10-05", null), "From 5 Oct");
    assert.equal(dateRange(null, "2026-10-19"), "Until 19 Oct");
    assert.equal(dateRange(null, null), "Not scheduled");
  });
  test("activity time is in IST", () => {
    assert.equal(activityTime("2026-11-12T09:35:00Z"), "12 Nov, 3:05 pm");
    assert.equal(activityTime("2026-11-12T18:30:00"), "13 Nov, 12:00 am");
    assert.equal(activityTime(null), "");
  });
});

describe("difficulty", () => {
  test("in order, with the words a teacher uses", () => {
    assert.equal(difficultyLine({ "2": 10, "1": 4 }), "Easy 4 · Medium 10");
    assert.equal(difficultyLine({}), "No questions yet");
  });
  test("questions with no difficulty are not called missing", () => {
    assert.equal(difficultyLine({ none: 500 }), "Not rated yet");
    assert.equal(difficultyLine({ "1": 4, none: 6 }), "Easy 4 · Not rated 6");
  });
});

describe("lockRange (A-021: each kind of account has its own lock)", () => {
  test("students 2, teachers 5, admins 15 gives the range", () => {
    assert.deepEqual(lockRange([2, 5, 15, 15], 15), { value: "2 to 15 minutes", varies: true });
  });
  test("one figure for every account is said once", () => {
    assert.deepEqual(lockRange([15, 15], 15), { value: "15 minutes", varies: false });
    assert.deepEqual(lockRange([1], 15), { value: "1 minute", varies: false });
  });
  test("an older server, with no figure per account, falls back to its single one", () => {
    assert.deepEqual(lockRange([undefined, undefined], 15), { value: "15 minutes", varies: false });
  });
});

// A-050 (Phase 4 Batch 3): masthead figures read "28431". Every numeric
// masthead tile goes through CountUp, so the grouping lives there.
describe("figures are grouped as people in India write them", () => {
  test("formatCount", () => {
    assert.equal(formatCount(28431), "28,431");
    assert.equal(formatCount(123456), "1,23,456");
    assert.equal(formatCount(999), "999");
    assert.equal(formatCount(0), "0");
    assert.equal(formatCount(7.5), "7.5");
    assert.equal(formatCount(1234.567), "1,234.57");
  });
  test("CountUp prints every figure through formatCount", () => {
    const countUp = source("components/ui/CountUp.tsx");
    assert.match(countUp, /formatCount\(value\)/);
    assert.match(countUp, /formatCount\(shown\)/);
    assert.doesNotMatch(countUp, /\{value\}|\{shown\}/);
  });
});

// A-051 (P4-D10): a school sees approved counts only, with nothing of
// Krama's review backlog, and no Board filter with one board to choose.
describe("a school's Question Bank", () => {
  const bank = source("components/overview/QuestionBank.tsx");
  test("the Approved figure, its share and the waiting count are the Super Admin's only", () => {
    assert.match(bank, /\.\.\.\(platform\s*\?\s*\[\s*\{\s*label: "Approved"/);
    assert.match(bank, /\{platform \? <TH align="right">Approved<\/TH> : null\}/);
    assert.match(bank, /\{platform \? \(\s*<TD align="right" className="tabular">\s*\{formatCount\(chapter\.approved\)\}/);
    assert.match(bank, /hint: data \? "Ready for your students"/);
  });
  test("the Board filter shows only when there is a choice", () => {
    assert.match(bank, /\{boardOptions\.length > 1 \? \(\s*<SelectField label="Board"/);
  });
});
