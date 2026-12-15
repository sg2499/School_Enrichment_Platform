// Phase 5 Batch 3 (NEW-P5-3, 15 Dec 2026): the School Setup import waits long
// enough for the largest workbook, and the screen says a large one takes time.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

import { IMPORT_TIMED_OUT, IMPORT_TIMEOUT_MS, IMPORT_WAIT_NOTE } from "../../.test-build/lib/schoolSetupImport.mjs";

const screen = readFileSync(new URL("../../components/school/SchoolSetup.tsx", import.meta.url), "utf-8");

describe("School Setup import wait", () => {
  test("the import waits ten minutes, far past the 90 seconds every other request waits", () => {
    assert.equal(IMPORT_TIMEOUT_MS, 600000);
    assert.match(screen, /"\/roster\/setup\/import",[\s\S]{0,120}timeout: IMPORT_TIMEOUT_MS/);
  });

  test("only the import waits longer: the check keeps the usual wait", () => {
    assert.doesNotMatch(screen, /"\/roster\/setup\/check",[^\n]*timeout/);
  });

  test("the screen tells the admin a large workbook takes a few minutes, in plain words", () => {
    assert.equal(
      IMPORT_WAIT_NOTE,
      "A large workbook can take a few minutes to import. Keep this page open until the slips appear.",
    );
    assert.match(screen, /\{IMPORT_WAIT_NOTE\}/);
  });

  test("if the wait runs out, the admin is told how to find the slips, not just to try again", () => {
    assert.match(screen, /kind === "timeout"\) setProblem\(IMPORT_TIMED_OUT\)/);
    assert.match(IMPORT_TIMED_OUT, /may still finish/);
    assert.match(IMPORT_TIMED_OUT, /New Slips/);
    // New Slips makes students' slips only: new teachers are told where theirs come from (R5-3).
    assert.match(IMPORT_TIMED_OUT, /Reset Password on each new teacher under Teachers & Students/);
    assert.doesNotMatch(IMPORT_TIMED_OUT, /error|failed/i);
  });
});
