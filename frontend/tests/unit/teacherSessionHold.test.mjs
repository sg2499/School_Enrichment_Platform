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
  teacherShellMounted,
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

  test("a read does not, until a change has been held", () => {
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "get" }), false);
    assert.equal(shouldHoldTeacherPage("TEACHER", {}), false);
    holdTeacherSession();
    assert.equal(isTeacherSessionHeld(), true);
    // A reload after the failed save must not take the page away either.
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "get" }), true);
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
    holdTeacherSession();
    releaseTeacherSession();
    assert.equal(isTeacherSessionHeld(), false);
    assert.equal(shouldHoldTeacherPage("TEACHER", { method: "get" }), false);
  });
});
