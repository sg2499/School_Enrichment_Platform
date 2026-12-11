/**
 * R4 Chat C (11 Dec 2026). A school never reads Krama's review state
 * (P4-D10): New Paper and the teacher's dashboard say what is ready, not
 * what is "approved" (NEW-P4B4-1). And the sign-in's "Switch To" follows the
 * house Title Case (NEW-SIGNIN-2).
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

const read = (path) => readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");

/** The text a person reads: JSX text and string literals, not comments or names. */
function shown(source) {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/^\s*\/\/.*$/gm, "")
    .replace(/\bapprovedPatterns\b/g, "");
}

describe("New Paper and the teacher's dashboard say what is ready", () => {
  const papers = shown(read("components/mockPapers/MockPapers.tsx"));
  const dashboard = shown(read("app/teacher/dashboard/page.tsx"));

  test("no word of Krama's review reaches a teacher or a School Admin", () => {
    for (const [name, text] of [["MockPapers", papers], ["teacher dashboard", dashboard]]) {
      assert.doesNotMatch(text, /not approved yet/i, name);
      assert.doesNotMatch(text, /approved (question|questions|patterns)/i, name);
    }
  });

  test("a chapter reads how many question patterns are ready, singular for one", () => {
    const raw = read("components/mockPapers/MockPapers.tsx");
    assert.match(raw, /question \$\{c\.approvedPatterns === 1 \? "pattern" : "patterns"\} ready/);
    assert.match(papers, /"No questions for papers in this chapter yet"/);
  });

  test("the paper's sections say whether enough questions are ready", () => {
    assert.match(papers, /enough questions ready \(\{supply\.patterns\} to choose from\)/);
    assert.match(papers, /not enough questions ready: \{supply\.filled\} of \{supply\.places\} places can be filled/);
    assert.match(papers, /need more questions than these chapters have ready/);
    assert.match(papers, /have enough questions ready for every section/);
    assert.match(dashboard, /every skill has questions ready/);
  });
});

describe("the sign-in", () => {
  test("the right-way-in button reads Switch To, in Title Case", () => {
    const login = read("app/login/page.tsx");
    assert.match(login, /Switch To \{SIGN_IN_COPY\[rightWayIn\]\.tab\}/);
    assert.doesNotMatch(login, /Switch to \{/);
  });
});
