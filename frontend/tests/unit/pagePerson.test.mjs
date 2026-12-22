/**
 * lib/pagePerson.ts -- a page is answered, and saves, only as the person it
 * was opened for (R6-1, Phase 6 re-audit, 22 Dec 2026).
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { beforeEach, describe, test } from "node:test";

import {
  forgetPagePerson,
  isSomeoneElses,
  pageOpenedFor,
  pagePersonFor,
  personToName,
} from "../../.test-build/lib/pagePerson.mjs";

beforeEach(() => forgetPagePerson());

describe("who a page was opened for", () => {
  test("is not known until the server has said", () => {
    assert.equal(pagePersonFor("TEACHER"), null);
    assert.equal(personToName("TEACHER", {}), null);
    pageOpenedFor(null);
    pageOpenedFor({ id: "", role: "TEACHER" });
    pageOpenedFor({ id: "neha" });
    assert.equal(pagePersonFor("TEACHER"), null);
  });

  test("is named with every ordinary request of that role", () => {
    pageOpenedFor({ id: "neha", role: "TEACHER" });
    assert.equal(personToName("TEACHER", {}), "neha");
    assert.equal(personToName("TEACHER", { method: "post", keepPageOnSessionEnd: true }), "neha");
  });

  test("is never named to another role's session", () => {
    // Ajay and the Super Admin both work under /admin, in different tabs or
    // one after the other in the same one.
    pageOpenedFor({ id: "ajay", role: "ADMIN" });
    for (const role of ["SUPER_ADMIN", "TEACHER", "STUDENT", null, undefined, ""]) {
      assert.equal(personToName(role, {}), null, String(role));
    }
    pageOpenedFor({ id: "krama", role: "SUPER_ADMIN" });
    assert.equal(personToName("ADMIN", {}), "ajay");
    assert.equal(personToName("SUPER_ADMIN", {}), "krama");
  });

  test("is not named when the question is who is signed in now", () => {
    pageOpenedFor({ id: "neha", role: "TEACHER" });
    assert.equal(personToName("TEACHER", { pageSessionCheck: true }), null);
    assert.equal(personToName("TEACHER", { asksWhoIsSignedIn: true }), null);
  });

  test("changes when a page opens for someone else", () => {
    pageOpenedFor({ id: "neha", role: "TEACHER" });
    pageOpenedFor({ id: "ravi", role: "TEACHER" });
    assert.equal(personToName("TEACHER", {}), "ravi");
  });

  test("is forgotten when the sign-in page opens, so a first password is not chosen in the last person's name", () => {
    pageOpenedFor({ id: "ananya", role: "STUDENT" });
    pageOpenedFor({ id: "neha", role: "TEACHER" });
    forgetPagePerson();
    assert.equal(personToName("STUDENT", {}), null);
    assert.equal(personToName("TEACHER", {}), null);
  });
});

describe("the profile this browser stores", () => {
  test("is left alone when it belongs to whoever signed in after", () => {
    pageOpenedFor({ id: "neha", role: "TEACHER" });
    assert.equal(isSomeoneElses("TEACHER", "ravi"), true);
  });

  test("is this page's to clear otherwise", () => {
    assert.equal(isSomeoneElses("TEACHER", "ravi"), false); // not known whose page this is
    pageOpenedFor({ id: "neha", role: "TEACHER" });
    assert.equal(isSomeoneElses("TEACHER", "neha"), false);
    assert.equal(isSomeoneElses("TEACHER", null), false);
    assert.equal(isSomeoneElses("ADMIN", "ajay"), false);
    assert.equal(isSomeoneElses(null, "ravi"), false);
  });
});
