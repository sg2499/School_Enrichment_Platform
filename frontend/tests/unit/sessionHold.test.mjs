/**
 * lib/sessionHold.ts -- typed work is not thrown away when a session ends,
 * in the teacher's workspace (NEW-A007-1, Phase 3) and the admins' (#297,
 * Phase 6 Batch 4). Which refusals keep the page, and how the hold is
 * released.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, test } from "node:test";

import {
  holdSession,
  holdsPages,
  isSessionHeld,
  leavingOnPurpose,
  readyToSave,
  releaseSessionHold,
  shouldHoldPage,
  sessionHoldNotice,
  signedInAgain,
  workspaceShellMounted,
  wasChangeRequest,
} from "../../.test-build/lib/sessionHold.mjs";

describe("with no teacher workspace on screen", () => {
  test("nothing is held: there is no banner to say how to get back in", () => {
    // Choosing a password, say: that page has no RoleShell.
    assert.equal(shouldHoldPage("TEACHER", { method: "post" }), false);
  });
});

describe("which refusals keep a teacher's page", () => {
  let gone = () => {};
  beforeEach(() => {
    gone = workspaceShellMounted();
  });
  afterEach(() => {
    releaseSessionHold();
    gone();
  });

  test("the rule ends when the workspace goes", () => {
    gone();
    assert.equal(shouldHoldPage("TEACHER", { method: "post" }), false);
    gone = workspaceShellMounted();
    assert.equal(shouldHoldPage("TEACHER", { method: "post" }), true);
  });

  test("a change refused in the teacher workspace keeps the page", () => {
    for (const method of ["post", "put", "patch", "delete", "PUT"]) {
      assert.equal(shouldHoldPage("TEACHER", { method }), true, method);
    }
  });

  test("a read refused after the session ended keeps the page too (R3-5)", () => {
    // A teacher back after the idle limit who first opens something to read
    // (another child's report preview) must not lose what they typed.
    assert.equal(shouldHoldPage("TEACHER", { method: "get" }), true);
    assert.equal(shouldHoldPage("TEACHER", {}), true);
  });

  test("only a change is reported as not saved", () => {
    assert.equal(wasChangeRequest({ method: "post" }), true);
    assert.equal(wasChangeRequest({ method: "get", onBehalfOfChange: true }), true);
    assert.equal(wasChangeRequest({ method: "get" }), false);
    assert.equal(wasChangeRequest(undefined), false);
  });

  test("the banner gives the server's reason, and says what to try again only after a change", () => {
    const idle = "You were signed out after 2 hours with no activity. Sign in again to carry on.";
    holdSession(idle, false);
    assert.ok(sessionHoldNotice().startsWith(idle));
    assert.doesNotMatch(sessionHoldNotice(), /not saved|try that again/);
    assert.match(sessionHoldNotice(), /Keep this page open/);
    holdSession(idle, true);
    assert.match(sessionHoldNotice(), /Your last change was not saved/);
    // A later read never takes that back.
    holdSession(idle, false);
    assert.match(sessionHoldNotice(), /Your last change was not saved/);
  });

  test("what to try again fits every button, not only Save (NEW-P6-8)", () => {
    // Import, Publish and Sign Out of All Devices are refused the same way.
    holdSession("Your session has ended.", true);
    assert.match(sessionHoldNotice(), /come back here and try that again\.$/);
    assert.doesNotMatch(sessionHoldNotice(), /press Save/);
  });

  test("somebody else signing in here replaces the first reason (R6-1)", () => {
    releaseSessionHold();
    const idle = "You were signed out after 2 hours with no activity. Sign in again to carry on.";
    const other = "Another teacher has signed in to Krama in this browser since this page was opened. Sign in as yourself to carry on.";
    holdSession(idle, true);
    holdSession(other, false, true, true);
    assert.ok(sessionHoldNotice().startsWith(other));
    assert.doesNotMatch(sessionHoldNotice(), /2 hours/);
    // What was not saved is still not saved.
    assert.match(sessionHoldNotice(), /Your last change was not saved/);
    // And it is then the reason that is kept.
    holdSession("You're not signed in.", false);
    assert.ok(sessionHoldNotice().startsWith(other));
  });

  test("a deactivated person is still told that first, whoever has signed in since", () => {
    releaseSessionHold();
    const why = "Your account has been deactivated. Please ask your school admin if you need it back.";
    holdSession(why, false, false);
    holdSession("Another teacher has signed in.", true, true, true);
    assert.ok(sessionHoldNotice().startsWith(why));
    assert.match(sessionHoldNotice(), /so you can copy it/);
  });

  test("a deactivated account is offered the copy, not a sign-in it cannot make", () => {
    releaseSessionHold();
    const why = "Your account has been deactivated. Please ask your school admin if you need it back.";
    holdSession(why, false, false);
    assert.ok(sessionHoldNotice().startsWith(why));
    assert.match(sessionHoldNotice(), /still on this page, so you can copy it/);
    assert.doesNotMatch(sessionHoldNotice(), /signed in again|try that again/);
    holdSession("Later.", true, true);
    assert.match(sessionHoldNotice(), /Your last change was not saved/);
    assert.doesNotMatch(sessionHoldNotice(), /signed in again/);
  });

  test("a later refusal keeps the first reason the session ended", () => {
    releaseSessionHold();
    const idle = "You were signed out after 2 hours with no activity. Sign in again to carry on.";
    holdSession(idle, false);
    holdSession("Something later.", true);
    assert.ok(sessionHoldNotice().startsWith(idle));
    assert.doesNotMatch(sessionHoldNotice(), /Something later/);
    assert.match(sessionHoldNotice(), /Your last change was not saved/);
  });

  test("the check made while recovering a refused change counts as the change", () => {
    assert.equal(shouldHoldPage("TEACHER", { method: "get", onBehalfOfChange: true }), true);
  });

  test("a page opening still goes to the sign-in page", () => {
    holdSession();
    assert.equal(shouldHoldPage("TEACHER", { method: "get", pageSessionCheck: true }), false);
  });

  test("the student's workspace, and no workspace, are untouched", () => {
    // A child's pages keep A-007's rules (keepPageOnSessionEnd on their own).
    for (const role of ["STUDENT", null]) {
      assert.equal(shouldHoldPage(role, { method: "post" }), false, String(role));
      assert.equal(shouldHoldPage(role, { method: "get" }), false, String(role));
    }
  });

  test("released when the teacher is back", () => {
    holdSession("Gone.", true);
    releaseSessionHold();
    assert.equal(isSessionHeld(), false);
    assert.doesNotMatch(sessionHoldNotice(), /Gone\.|not saved/);
  });
});

// #297 (Phase 6 Batch 4, 18 Dec 2026): the School Admin's and the Super
// Admin's pages stay too.
describe("an admin's page", () => {
  let gone = () => {};
  beforeEach(() => {
    gone = workspaceShellMounted();
  });
  afterEach(() => {
    signedInAgain();
    gone();
  });

  test("the teacher's and both admins' workspaces hold; the student's and none don't", () => {
    for (const role of ["TEACHER", "ADMIN", "SUPER_ADMIN"]) assert.equal(holdsPages(role), true, role);
    for (const role of ["STUDENT", null, undefined, ""]) assert.equal(holdsPages(role), false, String(role));
  });

  test("a School Admin's change or read refused after the 12-hour limit keeps the page", () => {
    for (const method of ["post", "put", "patch", "delete", "get"]) {
      assert.equal(shouldHoldPage("ADMIN", { method }), true, method);
    }
  });

  test("so does the Super Admin's", () => {
    for (const method of ["post", "put", "get"]) {
      assert.equal(shouldHoldPage("SUPER_ADMIN", { method }), true, method);
    }
  });

  test("the banner gives the admin's own reason first", () => {
    const cap = "Your session has reached its 12-hour limit, so you have been signed out. Sign in again to carry on.";
    holdSession(cap, true);
    assert.ok(sessionHoldNotice().startsWith(cap));
    assert.match(sessionHoldNotice(), /Your last change was not saved\. Keep this page open/);
  });

  test("a paused school's admin is offered the copy", () => {
    holdSession("This school's access to Krama is paused.", true, false);
    assert.match(sessionHoldNotice(), /still on this page, so you can copy it/);
    assert.doesNotMatch(sessionHoldNotice(), /signed in again/);
  });

  test("(guard) a page opening still goes to the sign-in page", () => {
    assert.equal(shouldHoldPage("ADMIN", { method: "get", pageSessionCheck: true }), false);
    assert.equal(shouldHoldPage("SUPER_ADMIN", { method: "get", pageSessionCheck: true }), false);
  });

  test("(guard) with no workspace on screen, nothing is held", () => {
    gone();
    assert.equal(shouldHoldPage("ADMIN", { method: "post" }), false);
    assert.equal(shouldHoldPage("SUPER_ADMIN", { method: "post" }), false);
    gone = workspaceShellMounted();
  });
});

describe("a sign-out the person chose", () => {
  let gone = () => {};
  beforeEach(() => {
    gone = workspaceShellMounted();
  });
  afterEach(() => {
    signedInAgain();
    gone();
  });

  test("is not held: a refusal on the way out goes to sign-in", () => {
    // Signing out, a password change, signing this device or every device out.
    leavingOnPurpose();
    for (const role of ["TEACHER", "ADMIN", "SUPER_ADMIN"]) {
      assert.equal(shouldHoldPage(role, { method: "get" }), false, role);
    }
  });

  test("takes down a hold already showing", () => {
    holdSession("Gone.", true);
    leavingOnPurpose();
    assert.equal(isSessionHeld(), false);
  });

  test("ends when a page next opens signed in", () => {
    leavingOnPurpose();
    signedInAgain();
    assert.equal(shouldHoldPage("ADMIN", { method: "post" }), true);
    assert.equal(shouldHoldPage("TEACHER", { method: "post" }), true);
  });
});

describe("coming back after signing in again in another tab", () => {
  test("releases only once nothing is owed that every save would be refused for", () => {
    assert.equal(readyToSave({ role: "ADMIN", twoFactorEnabled: true }), true);
    assert.equal(readyToSave({ role: "SUPER_ADMIN", twoFactorEnabled: true, mustChangePassword: false }), true);
    assert.equal(readyToSave({ role: "TEACHER" }), true);
    // A reset admin signed in with a temporary password, or before setting
    // up two-factor again: the next Save would be sent to that step.
    assert.equal(readyToSave({ role: "ADMIN", twoFactorEnabled: true, mustChangePassword: true }), false);
    assert.equal(readyToSave({ role: "ADMIN", twoFactorEnabled: false }), false);
    assert.equal(readyToSave({ role: "SUPER_ADMIN" }), false);
    assert.equal(readyToSave({ role: "TEACHER", mustChangePassword: true }), false);
    assert.equal(readyToSave({ role: "STUDENT", mustChangePassword: true }), false);
  });
});
