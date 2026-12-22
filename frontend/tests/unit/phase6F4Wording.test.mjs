/**
 * Phase 6 F4 (21 Dec 2026): the sentences and the year the rehearsal found
 * wrong. Each test names the issue it holds shut.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { deactivateQuestion, statusOutcome, unlockOutcome } from "../../.test-build/lib/personEdit.mjs";
import { approvedNotice, mockPapersHeader, versionsSentence, withdrawnNotice } from "../../.test-build/lib/mockPapers.mjs";
import { makeCurrentQuestion, suggestedYear } from "../../.test-build/lib/assessment.mjs";
import { resetTwoFactorPoints } from "../../.test-build/lib/twoFactorCopy.mjs";

describe("People: Deactivate asks, and every action says what happened (#13, #8)", () => {
  test("the question names the role and what deactivating does", () => {
    const admin = deactivateQuestion("ADMIN");
    assert.equal(admin.eyebrow, "Deactivate School Admin");
    assert.deepEqual(admin.points, [
      "They are signed out on every device straight away.",
      "They can't sign in until someone reactivates them.",
    ]);
    assert.ok(deactivateQuestion("STUDENT").points.includes("Their practice, marks and reports are kept."));
    assert.ok(deactivateQuestion("TEACHER").points.includes("If they teach a class, you are asked about it next."));
  });

  test("the outcome sentences", () => {
    assert.equal(statusOutcome("Rehearsal Admin Two", false), "Rehearsal Admin Two is deactivated and has been signed out on every device.");
    assert.equal(statusOutcome("Rehearsal Admin Two", true), "Rehearsal Admin Two is active again and can sign in with the password they already have.");
    assert.equal(unlockOutcome("Ananya Roy"), "Ananya Roy can sign in again. Their password hasn't changed.");
  });
});

describe("Mock Papers: the header by role, and the counts (#12, #11)", () => {
  test("only a teacher is told they approve", () => {
    assert.match(mockPapersHeader("TEACHER"), /You preview and approve each paper/);
    assert.equal(
      mockPapersHeader("ADMIN"),
      "Papers your teachers have made for their sections. Each teacher previews and approves their own; you can open any paper, and delete one when it can't be avoided.",
    );
    assert.doesNotMatch(mockPapersHeader("ADMIN"), /You preview/);
    assert.doesNotMatch(mockPapersHeader("SUPER_ADMIN"), /You preview/);
  });

  test("no '0 students', and one student is one", () => {
    assert.equal(versionsSentence(0), "Below is a sample copy. No student has a version of this paper yet.");
    assert.match(versionsSentence(1), /This section's 1 student has their own version/);
    assert.match(versionsSentence(25), /Each of the 25 students has their own version/);
    assert.equal(approvedNotice(25), "Approved. 25 students each have their own version, ready when the paper opens.");
    assert.equal(approvedNotice(1), "Approved. This section's 1 student has their own version, ready when the paper opens.");
    assert.doesNotMatch(approvedNotice(0), /\b0 students/);
  });

  test("a withdrawn paper says no student sees it, and keeps the reason as typed", () => {
    assert.equal(withdrawnNotice(null), "Withdrawn. No student sees this paper.");
    assert.equal(withdrawnNotice("  "), "Withdrawn. No student sees this paper.");
    assert.equal(
      withdrawnNotice("Wrong chapter, sorry!"),
      "Withdrawn. No student sees this paper. The reason given: Wrong chapter, sorry!",
    );
  });
});

describe("Assessment Schemes: Add Year offers the next year; Make Current asks first", () => {
  const y = (startDate, endDate) => ({ startDate, endDate });

  test("no year yet: today's school year", () => {
    assert.deepEqual(suggestedYear([], "2026-12-21"), { label: "2026-27", start: "2026-04-01", end: "2027-03-31" });
    assert.deepEqual(suggestedYear([], "2027-02-10"), { label: "2026-27", start: "2026-04-01", end: "2027-03-31" });
  });

  test("with the current year: the one after it (the rehearsal opened on 2026-27 again)", () => {
    assert.deepEqual(suggestedYear([y("2026-04-01", "2027-03-31")], "2026-12-21"), {
      label: "2027-28",
      start: "2027-04-01",
      end: "2028-03-31",
    });
  });

  test("a future year already added: the year after that, whatever order they come in", () => {
    const years = [y("2027-04-01", "2028-03-31"), y("2026-04-01", "2027-03-31")];
    assert.deepEqual(suggestedYear(years, "2026-12-21"), { label: "2028-29", start: "2028-04-01", end: "2029-03-31" });
  });

  test("a year ending on 29 February carries on from 1 March", () => {
    assert.deepEqual(suggestedYear([y("2027-03-01", "2028-02-29")], "2027-06-01"), {
      label: "2028-29",
      start: "2028-03-01",
      end: "2029-02-28",
    });
  });

  test("a June-to-May school keeps its own dates", () => {
    assert.deepEqual(suggestedYear([y("2026-06-01", "2027-05-31")], "2026-12-21"), {
      label: "2027-28",
      start: "2027-06-01",
      end: "2028-05-31",
    });
  });

  test("a newest year long past: today's school year, not the one after the old one", () => {
    assert.deepEqual(suggestedYear([y("2023-04-01", "2024-03-31")], "2026-12-21"), {
      label: "2026-27",
      start: "2026-04-01",
      end: "2027-03-31",
    });
  });

  test("Make Current names what changes and what doesn't", () => {
    const q = makeCurrentQuestion("2027-28");
    assert.equal(q.title, "Make 2027-28 the Current Year?");
    assert.match(q.body, /^Assessment Schemes, Marks and Report Cards open on 2027-28 from now on, for everyone at your school\./);
    assert.match(q.body, /nothing already saved or issued changes\.$/);
    assert.match(makeCurrentQuestion("2027-28", true).body, /everyone at this school/);
  });
});

describe("Reset Two-Factor names the admin in full", () => {
  test("not by the first word of their name", () => {
    assert.equal(resetTwoFactorPoints("Rehearsal Admin Two")[0], "Rehearsal Admin Two's authenticator app and backup codes stop working straight away.");
  });
});
