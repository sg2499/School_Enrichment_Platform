/**
 * lib/adminVariant.ts -- which admin a fresh /admin tab belongs to
 * (NEW-R3S1-1, 7 Dec 2026): the server now answers a named role from that
 * role's own session only, so the tab must name the right one.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { chooseAdminVariant, otherAdminVariant } from "../../.test-build/lib/adminVariant.mjs";

const none = { tabRemembers: null, schoolAdminStored: false, superAdminStored: false, lastActiveRole: null };

describe("chooseAdminVariant", () => {
  test("a tab keeps what it remembers, whatever else the browser holds", () => {
    assert.deepEqual(
      chooseAdminVariant({ ...none, tabRemembers: "SUPER_ADMIN", schoolAdminStored: true, lastActiveRole: "ADMIN" }),
      { variant: "SUPER_ADMIN", guessed: false },
    );
    assert.deepEqual(chooseAdminVariant({ ...none, tabRemembers: "ADMIN", superAdminStored: true }), {
      variant: "ADMIN",
      guessed: false,
    });
  });

  test("a fresh tab with only the Super Admin's profile stored guesses the Super Admin", () => {
    assert.deepEqual(chooseAdminVariant({ ...none, superAdminStored: true, lastActiveRole: "TEACHER" }), {
      variant: "SUPER_ADMIN",
      guessed: true,
    });
  });

  test("a fresh tab with only the school admin signed in is the school admin's", () => {
    assert.deepEqual(chooseAdminVariant({ ...none, schoolAdminStored: true, lastActiveRole: "SUPER_ADMIN" }), {
      variant: "ADMIN",
      guessed: true,
    });
  });

  test("with both profiles stored, the one active most recently, as a guess", () => {
    const both = { ...none, schoolAdminStored: true, superAdminStored: true };
    assert.deepEqual(chooseAdminVariant({ ...both, lastActiveRole: "SUPER_ADMIN" }), { variant: "SUPER_ADMIN", guessed: true });
    assert.deepEqual(chooseAdminVariant({ ...both, lastActiveRole: "ADMIN" }), { variant: "ADMIN", guessed: true });
  });

  test("nobody to go by: ADMIN, as a guess", () => {
    assert.deepEqual(chooseAdminVariant(none), { variant: "ADMIN", guessed: true });
    assert.deepEqual(chooseAdminVariant({ ...none, schoolAdminStored: true, superAdminStored: true, lastActiveRole: "TEACHER" }), {
      variant: "ADMIN",
      guessed: true,
    });
  });

  test("the second try asks as the other admin", () => {
    assert.equal(otherAdminVariant("ADMIN"), "SUPER_ADMIN");
    assert.equal(otherAdminVariant("SUPER_ADMIN"), "ADMIN");
  });
});
