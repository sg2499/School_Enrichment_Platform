/**
 * components/mockPapers/SitPaper.tsx -- a child's unsaved answers are not
 * thrown away when their session ends during a mock paper (NEW-A007-2,
 * Phase 3). Every request the page makes carries KEEP_PAGE, except the two
 * named below; a new request added without it fails here.
 *
 * Read from the source: the component itself is not unit-testable here
 * (scripts/run-unit-tests.mjs transpiles lib/ modules only).
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const SOURCE = readFileSync(resolve(ROOT, "components/mockPapers/SitPaper.tsx"), "utf8");

/** Each `api.<method>(...)` call, as the text between its brackets. */
function apiCalls(source) {
  const calls = [];
  const pattern = /\bapi\s*\.\s*(get|post|put|patch|delete|request)\s*(<[^(]*>)?\s*\(/g;
  let match;
  while ((match = pattern.exec(source))) {
    let depth = 1;
    let i = pattern.lastIndex;
    while (depth > 0 && i < source.length) {
      if (source[i] === "(") depth += 1;
      else if (source[i] === ")") depth -= 1;
      i += 1;
    }
    calls.push({ method: match[1], args: source.slice(pattern.lastIndex, i - 1) });
  }
  return calls;
}

// Starting the paper (nothing typed yet; the sign-in page brings the child
// back) and the result page's background refresh (nothing typed there).
const ALLOWED_WITHOUT = [/\/start`/, /x-background-request/];

describe("a mock paper keeps the child's page when the session ends", () => {
  const calls = apiCalls(SOURCE);

  test("the page's requests are all found", () => {
    // Saves, hand-in and its reload, the reload after time is up, the PDF
    // upload and removal, choosing a question, the next section, starting,
    // and the result refresh.
    assert.ok(calls.length >= 10, `found ${calls.length}`);
    for (const method of ["get", "post", "put", "delete"]) {
      assert.ok(calls.some((c) => c.method === method), method);
    }
  });

  test("every request while sitting keeps the page", () => {
    for (const call of calls) {
      if (ALLOWED_WITHOUT.some((allowed) => allowed.test(call.args))) continue;
      assert.match(call.args, /KEEP_PAGE/, `api.${call.method}(${call.args.slice(0, 80)}...) does not keep the page`);
    }
  });

  test("only the two named requests go without it", () => {
    const without = calls.filter((call) => !/KEEP_PAGE/.test(call.args));
    assert.equal(without.length, 2, without.map((c) => c.args.slice(0, 60)).join(" | "));
  });

  test("KEEP_PAGE is what it says", () => {
    assert.match(SOURCE, /const KEEP_PAGE = \{ keepPageOnSessionEnd: true \} as const;/);
  });

  test("the page says how to get back, and sends what is waiting when the child is", () => {
    assert.match(SOURCE, /<SignInAgainBanner>/);
    assert.match(SOURCE, /useSessionReturn\(sessionEnded, userId, sessionBack\)/);
  });
});
