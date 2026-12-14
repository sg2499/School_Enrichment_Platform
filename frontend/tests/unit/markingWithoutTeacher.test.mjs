/**
 * lib/markingWithoutTeacher.ts -- Unassigned Marking's words, for each
 * sign-in (NEW-P4-4, 14 Dec 2026).
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  MARKING_WITHOUT_TEACHER_HREF,
  MARKING_WITHOUT_TEACHER_TITLE,
  REASON_LABEL,
  SUPER_ADMIN_READ_ONLY,
  lastYearSentences,
  bySection,
  dashboardStep,
  emptyCopy,
  kindLabel,
  pageDescription,
  reasonSentence,
  setByLabel,
  waitingLine,
} from "../../.test-build/lib/markingWithoutTeacher.mjs";

const item = (over) => ({
  kind: "PRACTICE", id: "a", sectionKey: "l|A|c", sectionLabel: "5A Mathematics", title: "Fractions",
  setOn: null, setBy: { name: "Neha Banerjee", kind: "TEACHER", active: true }, reason: "NO_TEACHER",
  studentsWaiting: 1, answersWaiting: 2, oldestHandIn: null, attempts: [], ...over,
});

describe("the page", () => {
  test("its name and place, Title Case, short enough for the menu", () => {
    assert.equal(MARKING_WITHOUT_TEACHER_TITLE, "Unassigned Marking");
    assert.equal(MARKING_WITHOUT_TEACHER_HREF, "/admin/marking");
  });
  test("each reason has a Title Case label", () => {
    assert.deepEqual(REASON_LABEL, {
      NO_TEACHER: "No Teacher Now",
      LAST_YEAR: "Set Last School Year",
      TEACHER_LEFT: "Its Teacher Has Left",
      SET_BY_ADMIN: "Set by an Admin",
    });
    assert.equal(kindLabel("PRACTICE"), "Practice");
    assert.equal(kindLabel("MOCK_PAPER"), "Mock Paper");
  });
  test("the school admin is told to mark; the Super Admin that the school's admin does", () => {
    for (const reason of Object.keys(REASON_LABEL)) {
      const admin = reasonSentence(reason, "ADMIN");
      const sup = reasonSentence(reason, "SUPER_ADMIN");
      assert.notEqual(admin, sup, reason);
      assert.match(sup, /school's admin/, reason);
      assert.doesNotMatch(admin, /school's admin/, reason);
    }
    assert.equal(
      reasonSentence("LAST_YEAR", "ADMIN"),
      "Set before this school year began. A new year's teacher doesn't see last year's work, so it is marked here.",
    );
    assert.match(reasonSentence("NO_TEACHER", "ADMIN"), /assign a teacher/);
    assert.match(pageDescription("ADMIN"), /Mark them here\.$/);
    assert.equal(
      pageDescription("SUPER_ADMIN", "ABC Public School"),
      "Written answers at ABC Public School that no teacher can mark now. The school's admin marks them; this view is read-only.",
    );
    assert.match(emptyCopy("SUPER_ADMIN", "ABC Public School").description, /at ABC Public School/);
    assert.equal(emptyCopy("ADMIN").title, "Nothing Waiting");
    assert.match(SUPER_ADMIN_READ_ONLY, /Its admin marks it on Unassigned Marking\./);
  });
});

describe("who set it", () => {
  test("a child's own practice, a teacher who has left, and nobody recorded", () => {
    assert.equal(setByLabel({ name: null, kind: "STUDENT", active: true }), "The Student (Own Practice)");
    assert.equal(setByLabel({ name: "Neha Banerjee", kind: "TEACHER", active: false }), "Neha Banerjee (No Longer Active)");
    assert.equal(setByLabel({ name: "Neha Banerjee", kind: "TEACHER", active: true }), "Neha Banerjee");
    assert.equal(setByLabel({ name: null, kind: "UNKNOWN", active: true }), "Not Recorded");
  });
  test("how much is waiting", () => {
    assert.equal(waitingLine({ studentsWaiting: 1, answersWaiting: 1 }), "1 Student · 1 Answer to Mark");
    assert.equal(waitingLine({ studentsWaiting: 3, answersWaiting: 5 }), "3 Students · 5 Answers to Mark");
  });
});

describe("by class", () => {
  test("classes in the server's order, chosen students last", () => {
    const groups = bySection([
      item({ id: "x", sectionKey: null, sectionLabel: null }),
      item({ id: "a" }),
      item({ id: "b", sectionKey: "l|B|c", sectionLabel: "5B Mathematics" }),
      item({ id: "c" }),
    ]);
    assert.deepEqual(groups.map((g) => [g.label, g.items.map((i) => i.id)]), [
      ["5A Mathematics", ["a", "c"]],
      ["5B Mathematics", ["b"]],
      ["Chosen Students", ["x"]],
    ]);
  });
});

describe("the dashboard step", () => {
  test("only when something is waiting", () => {
    assert.equal(dashboardStep(0), null);
    assert.equal(dashboardStep(null), null);
    assert.equal(dashboardStep(undefined), null);
    assert.equal(dashboardStep(1).title, "1 written answer has no teacher to mark it");
    assert.equal(dashboardStep(4).title, "4 written answers have no teacher to mark them");
    assert.match(dashboardStep(4).body, /Unassigned Marking/);
  });
});

describe("the dialogs' line", () => {
  test("a class with last school year's work still waiting", () => {
    assert.deepEqual(
      lastYearSentences([
        { label: "5A Mathematics", withoutTeacher: 1 },
        { label: "5B Mathematics", withoutTeacher: 0 },
        { label: "7A Mathematics", withoutTeacher: 3 },
        { label: "7B Mathematics" },
      ]),
      [
        "5A Mathematics also has 1 practice set or mock paper from last school year still waiting for marks. No new teacher can mark it, so it is marked on Unassigned Marking.",
        "7A Mathematics also has 3 practice sets or mock papers from last school year still waiting for marks. No new teacher can mark them, so they are marked on Unassigned Marking.",
      ],
    );
  });
});
