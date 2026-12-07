/**
 * lib/pageSignedOut.ts -- RoleShell's session chip follows a page that is
 * holding typed work after its session ended (R3-3, 4 Dec 2026).
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { anyPageWaitingForSignIn, pageWaitingForSignIn } from "../../.test-build/lib/pageSignedOut.mjs";

describe("the signed-out page marker", () => {
  test("is on while any page waits, and off when the last one stops", () => {
    assert.equal(anyPageWaitingForSignIn(), false);
    const first = pageWaitingForSignIn();
    const second = pageWaitingForSignIn();
    assert.equal(anyPageWaitingForSignIn(), true);
    first();
    assert.equal(anyPageWaitingForSignIn(), true);
    second();
    assert.equal(anyPageWaitingForSignIn(), false);
  });

  test("stopping twice counts once", () => {
    const done = pageWaitingForSignIn();
    done();
    done();
    assert.equal(anyPageWaitingForSignIn(), false);
    const other = pageWaitingForSignIn();
    assert.equal(anyPageWaitingForSignIn(), true);
    other();
  });
});
