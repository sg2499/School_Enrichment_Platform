/**
 * lib/personEdit.ts -- what People's Edit dialog sends and says
 * (A-039, NEW-P3-5; Phase 4 Batch 2, 8 Dec 2026).
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  codeEditable,
  codeLockedNote,
  contactChanged,
  contactNote,
  contactOutcome,
  editBody,
  formOf,
  moveNote,
  moveOutcome,
  normalMobile,
  placeOf,
} from "../../.test-build/lib/personEdit.mjs";

const child = {
  role: "STUDENT",
  fullName: "Aarav Sharma",
  code: "STU-KICS-0001",
  className: "5",
  section: "A",
  rollNumber: "3",
  neverSignedIn: true,
};

describe("editBody", () => {
  test("nothing changed sends nothing", () => {
    assert.equal(editBody(child, formOf(child)), null);
    assert.equal(editBody(child, { ...formOf(child), fullName: "  Aarav   Sharma ", section: "a" }), null);
  });

  test("a section change sends class and section together", () => {
    assert.deepEqual(editBody(child, { ...formOf(child), section: "b" }), { className: "5", section: "b" });
  });

  test("a cleared roll number is sent as empty", () => {
    assert.deepEqual(editBody(child, { ...formOf(child), rollNumber: " " }), { rollNumber: "" });
  });

  test("a code is sent only for someone who has never signed in", () => {
    assert.deepEqual(editBody(child, { ...formOf(child), code: "KICS-0412" }), { code: "KICS-0412" });
    const signed = { ...child, neverSignedIn: false };
    assert.equal(editBody(signed, { ...formOf(signed), code: "KICS-0412" }), null);
  });

  test("a teacher or admin sends no class fields", () => {
    const teacher = { role: "TEACHER", fullName: "Neha Rao", code: "TCH-KICS-0002", neverSignedIn: false };
    assert.deepEqual(editBody(teacher, { ...formOf(teacher), fullName: "Neha Rao M", section: "B" }), {
      fullName: "Neha Rao M",
    });
    assert.equal(codeEditable({ role: "ADMIN", fullName: "A", code: null, neverSignedIn: true }), false);
  });
});

describe("sentences", () => {
  test("the move note names both sections", () => {
    const note = moveNote("Aarav Sharma", "5A", "5B");
    assert.match(note, /^Aarav Sharma moves from 5A to 5B as soon as you save\./);
    assert.match(note, /Their marks and the work they have done stay with them\.$/);
    assert.equal(placeOf("5", " b "), "5B");
  });

  test("the outcome lists only what happened", () => {
    const base = { from: "5A", to: "5B", practiceRemoved: 0, practiceAdded: 0, papersRemoved: 0 };
    assert.equal(moveOutcome("Aarav", base), "Saved. Aarav is now in 5B. They had no unstarted work to move.");
    assert.equal(
      moveOutcome("Aarav", { ...base, practiceRemoved: 2, practiceAdded: 1, papersRemoved: 1 }),
      "Saved. Aarav is now in 5B. 2 practice sets from 5A came off their list, 1 practice set still due in 5B was added and 1 mock paper from 5A was taken off.",
    );
    assert.equal(
      moveOutcome("Aarav", { ...base, practiceAdded: 3 }),
      "Saved. Aarav is now in 5B. 3 practice sets still due in 5B were added.",
    );
  });

  test("a code that can't change says why", () => {
    assert.equal(codeLockedNote("STU-KICS-0001"), "STU-KICS-0001 is the code they sign in with. It can't be changed now that they have signed in.");
  });
});

// --- #290: a teacher's email and mobile (Phase 6 Batch 3b, 18 Dec 2026) -----------------------

const teacher = {
  role: "TEACHER",
  fullName: "Asha Rao",
  code: "TCH-ABC-0003",
  email: "asha@abcschool.in",
  mobile: "9876543210",
  neverSignedIn: false,
};

describe("a teacher's email and mobile", () => {
  test("the form starts from what they have", () => {
    const form = formOf(teacher);
    assert.equal(form.email, "asha@abcschool.in");
    assert.equal(form.mobile, "9876543210");
    assert.equal(formOf({ ...teacher, email: null, mobile: undefined }).mobile, "");
  });

  test("only what changed is sent, trimmed", () => {
    const form = { ...formOf(teacher), email: "  Asha.Rao@abcschool.in ", mobile: "9876500002" };
    assert.deepEqual(editBody(teacher, form), { email: "Asha.Rao@abcschool.in", mobile: "9876500002" });
  });

  test("the same email in capitals, or the same mobile with +91, is no change", () => {
    const form = { ...formOf(teacher), email: " ASHA@ABCSCHOOL.IN", mobile: "+91 98765-43210" };
    assert.equal(editBody(teacher, form), null);
    assert.equal(normalMobile("098765 43210"), "9876543210");
    assert.equal(normalMobile("919876543210"), "9876543210");
  });

  test("an emptied field is sent as empty, to clear it", () => {
    const form = { ...formOf(teacher), email: "  ", mobile: "" };
    assert.deepEqual(editBody(teacher, form), { email: "", mobile: "" });
  });

  test("a student's or an admin's is never sent", () => {
    const kid = { ...child, email: null };
    assert.equal(editBody(kid, { ...formOf(kid), email: "kid@abcschool.in", mobile: "9876543210" }), null);
    const admin = { role: "ADMIN", fullName: "Admin", code: null, email: "a@abcschool.in" };
    assert.equal(editBody(admin, { ...formOf(admin), email: "b@abcschool.in" }), null);
  });

  test("the dialog says they will be signed out and what still works", () => {
    const note = contactNote("Asha Rao");
    assert.match(note, /^Saving signs Asha Rao out on every device/);
    assert.match(note, /teacher code and their password still work/);
    assert.match(note, /import a workbook again/);
  });

  test("the page names every way they can sign in now", () => {
    assert.equal(
      contactOutcome("Asha Rao", { code: "TCH-ABC-0003", email: "asha.rao@abcschool.in", mobile: "9876500002" }),
      "Saved. Asha Rao has been signed out on every device. Tell them to sign in again with TCH-ABC-0003, asha.rao@abcschool.in or 9876500002, and the password they already use.",
    );
    assert.equal(
      contactOutcome("Asha Rao", { code: "TCH-ABC-0003", email: null, mobile: null }),
      "Saved. Asha Rao has been signed out on every device. Tell them to sign in again with TCH-ABC-0003, and the password they already use.",
    );
    assert.equal(contactChanged({ changed: ["fullName", "mobile"], moved: null, signIn: null }), true);
    assert.equal(contactChanged({ changed: ["fullName"], moved: null, signIn: null }), false);
  });
});
