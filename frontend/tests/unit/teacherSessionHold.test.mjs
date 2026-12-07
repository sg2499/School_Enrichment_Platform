/**
 * lib/teacherSessionHold.ts -- a teacher's typed work is not thrown away
 * when their session ends (NEW-A007-1, Phase 3). Which refusals keep the
 * page, and how the hold is released.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, test } from "node:test";

import {
  holdTeacherSession,
  isTeacherSessionHeld,
  releaseTeacherSession,
  shouldHoldTeacherPage,
  teacherHoldNotice,
  teacherShellMounted,
  wasChangeRequest,
} from "../../.test-build/lib/teacherSessionHold.mjs";

describe("with no teacher workspace on screen", () => {
  test("nothing is held: there is no banner to say how to get back in", () => {
    // Choosing a password, say: that page has no RoleShell.
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "post" }), false);
  });
});

describe("which refusals keep a teacher's page", () => {
  let gone = () => {};
  beforeEach(() => {
    gone = teacherShellMounted();
  });
  afterEach(() => {
    releaseTeacherSession();
    gone();
  });

  test("the rule ends when the workspace goes", () => {
    gone();
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "post" }), false);
    gone = teacherShellMounted();
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "post" }), true);
  });

  test("a change refused in the teacher workspace keeps the page", () => {
    for (const method of ["post", "put", "patch", "delete", "PUT"]) {
      assert.equal(shouldHoldTeacherPage("TEACHER", { method }), true, method);
    }
  });

  test("a read refused after the session ended keeps the page too (R3-5)", () => {
    // A teacher back after the idle limit who first opens something to read
    // (another child's report preview) must not lose what they typed.
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "get" }), true);
    assert.equal(shouldHoldTeacherPage("TEACHER", {}), true);
  });

  test("only a change is reported as not saved", () => {
    assert.equal(wasChangeRequest({ method: "post" }), true);
    assert.equal(wasChangeRequest({ method: "get", onBehalfOfChange: true }), true);
    assert.equal(wasChangeRequest({ method: "get" }), false);
    assert.equal(wasChangeRequest(undefined), false);
  });

  test("the banner gives the server's reason, and says Save again only after a change", () => {
    const idle = "You were signed out after 2 hours with no activity. Sign in again to carry on.";
    holdTeacherSession(idle, false);
    assert.ok(teacherHoldNotice().startsWith(idle));
    assert.doesNotMatch(teacherHoldNotice(), /not saved|press Save/);
    assert.match(teacherHoldNotice(), /Keep this page open/);
    holdTeacherSession(idle, true);
    assert.match(teacherHoldNotice(), /Your last change was not saved/);
    // A later read never takes that back.
    holdTeacherSession(idle, false);
    assert.match(teacherHoldNotice(), /Your last change was not saved/);
  });

  test("a deactivated account is offered the copy, not a sign-in it cannot make", () => {
    releaseTeacherSession();
    const why = "Your account has been deactivated. Please ask your school admin if you need it back.";
    holdTeacherSession(why, false, false);
    assert.ok(teacherHoldNotice().startsWith(why));
    assert.match(teacherHoldNotice(), /still on this page, so you can copy it/);
    assert.doesNotMatch(teacherHoldNotice(), /signed in again|press Save/);
    holdTeacherSession("Later.", true, true);
    assert.match(teacherHoldNotice(), /Your last change was not saved/);
    assert.doesNotMatch(teacherHoldNotice(), /signed in again/);
  });

  test("a later refusal keeps the first reason the session ended", () => {
    releaseTeacherSession();
    const idle = "You were signed out after 2 hours with no activity. Sign in again to carry on.";
    holdTeacherSession(idle, false);
    holdTeacherSession("Something later.", true);
    assert.ok(teacherHoldNotice().startsWith(idle));
    assert.doesNotMatch(teacherHoldNotice(), /Something later/);
    assert.match(teacherHoldNotice(), /Your last change was not saved/);
  });

  test("the check made while recovering a refused change counts as the change", () => {
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "get", onBehalfOfChange: true }), true);
  });

  test("a page opening still goes to the sign-in page", () => {
    holdTeacherSession();
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "get", pageSessionCheck: true }), false);
  });

  test("other workspaces are untouched", () => {
    for (const role of ["STUDENT", "ADMIN", "SUPER_ADMIN", null]) {
      assert.equal(shouldHoldTeacherPage(role, { method: "post" }), false, String(role));
    }
  });

  test("released when the teacher is back", () => {
    holdTeacherSession("Gone.", true);
    releaseTeacherSession();
    assert.equal(isTeacherSessionHeld(), false);
    assert.doesNotMatch(teacherHoldNotice(), /Gone\.|not saved/);
  });
});
