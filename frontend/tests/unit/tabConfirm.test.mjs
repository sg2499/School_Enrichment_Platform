/**
 * lib/tabConfirm.ts -- "Is this you?" on a shared computer (A-007).
 * Who is asked, when the question goes away, and what it shows: the name
 * and class, never the student code a child signs in with.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { beforeEach, describe, test } from "node:test";

import {
  confirmTab,
  forgetTab,
  isTabConfirmed,
  needsTabConfirmation,
  signOutFailedMessage,
  studentClassLabel,
  tabConfirmMessage,
} from "../../.test-build/lib/tabConfirm.mjs";

function fakeStorage() {
  const items = new Map();
  return {
    getItem: (key) => (items.has(key) ? items.get(key) : null),
    setItem: (key, value) => void items.set(key, String(value)),
    removeItem: (key) => void items.delete(key),
  };
}

const AARAV = {
  id: "user-aarav",
  role: "STUDENT",
  fullName: "Aarav Sharma",
  student: { id: "s1", schoolId: "sch", studentCode: "STU-KRAM-0007", className: "5", section: "A" },
};

beforeEach(() => {
  globalThis.sessionStorage = fakeStorage();
  forgetTab(); // also clears what the module keeps in memory
});

describe("who is asked", () => {
  test("a student in a tab nobody has used is asked", () => {
    assert.equal(needsTabConfirmation(AARAV), true);
  });

  test("after confirming in this tab, the same student is not asked again", () => {
    confirmTab(AARAV.id);
    assert.equal(isTabConfirmed(AARAV.id), true);
    assert.equal(needsTabConfirmation(AARAV), false);
  });

  test("a tab confirmed for one student does not let another through", () => {
    confirmTab("user-someone-else");
    assert.equal(needsTabConfirmation(AARAV), true);
  });

  test("signing out forgets the tab", () => {
    confirmTab(AARAV.id);
    forgetTab();
    assert.equal(needsTabConfirmation(AARAV), true);
  });

  test("teachers and admins are never asked", () => {
    for (const role of ["TEACHER", "ADMIN", "SUPER_ADMIN"]) {
      assert.equal(needsTabConfirmation({ id: "u", role }), false, role);
    }
  });

  test("with no storage at all, a student is asked, and answering still works", () => {
    delete globalThis.sessionStorage;
    assert.equal(needsTabConfirmation(AARAV), true);
    // Yes, Continue must not loop: the answer is kept for this page load.
    confirmTab(AARAV.id);
    assert.equal(needsTabConfirmation(AARAV), false);
    assert.equal(needsTabConfirmation({ ...AARAV, id: "user-someone-else" }), true);
    forgetTab();
    assert.equal(needsTabConfirmation(AARAV), true);
  });

  test("storage that throws is treated as no storage", () => {
    globalThis.sessionStorage = {
      getItem() {
        throw new Error("blocked");
      },
      setItem() {
        throw new Error("blocked");
      },
      removeItem() {
        throw new Error("blocked");
      },
    };
    assert.equal(needsTabConfirmation(AARAV), true);
    confirmTab(AARAV.id);
    assert.equal(needsTabConfirmation(AARAV), false);
    forgetTab();
    assert.equal(needsTabConfirmation(AARAV), true);
  });
});

describe("what it shows", () => {
  test("the name and class", () => {
    assert.equal(studentClassLabel(AARAV), "Class 5 A");
    assert.equal(
      tabConfirmMessage(AARAV),
      "This computer is still signed in as Aarav Sharma, Class 5 A. If that's you, carry on. If it isn't, sign that account out and sign in as yourself.",
    );
  });

  test("never the student code, which is what a child signs in with", () => {
    assert.ok(!tabConfirmMessage(AARAV).includes("STU-KRAM-0007"));
  });

  test("when Not Me could not sign the account out, it still says whose it is", () => {
    const problem = "We couldn't sign that account out.";
    assert.equal(
      signOutFailedMessage(problem, true, AARAV),
      "We couldn't sign that account out. This computer is still signed in as Aarav Sharma, Class 5 A.",
    );
    // No answer came: it may have gone through, so nothing is claimed.
    assert.equal(
      signOutFailedMessage(problem, false, AARAV),
      "We couldn't sign that account out. Until signing out works, treat this computer as still signed in as Aarav Sharma, Class 5 A.",
    );
    assert.ok(!signOutFailedMessage(problem, true, AARAV).includes("STU-KRAM-0007"));
  });

  test("a class with no section, and an account with no class", () => {
    assert.equal(studentClassLabel({ student: { className: "7" } }), "Class 7");
    assert.equal(studentClassLabel({ student: null }), null);
    assert.equal(
      tabConfirmMessage({ fullName: "Meera Iyer", student: null }),
      "This computer is still signed in as Meera Iyer. If that's you, carry on. If it isn't, sign that account out and sign in as yourself.",
    );
  });
});
