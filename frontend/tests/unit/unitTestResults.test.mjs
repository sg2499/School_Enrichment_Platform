// A-032 (16 Dec 2026): what scripts/run-unit-tests.mjs checks after the run.
// The results below have the shape scripts/unit-test-reporter.mjs writes,
// copied from real runs on Node 20.20, 22.23 and 24.22.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { findProblems } from "../../scripts/unit-test-results.mjs";

const ROOT = "/repo/frontend";
const key = (path) => (path.startsWith("/") ? path : `${ROOT}/${path}`);
const files = ["tests/unit/a.test.mjs", "tests/unit/b.test.mjs"];
const pass = (file, name, nesting = 0) => ({ passed: true, name, nesting, file: `${ROOT}/${file}`, error: null });

describe("the unit-test run check", () => {
  test("a run where every file gave tests and all passed has no problem", () => {
    const results = [pass(files[0], "one", 1), pass(files[0], "group"), pass(files[1], "two")];
    assert.deepEqual(findProblems({ results, files, key }), []);
  });

  test("a group that throws while it is set up is a problem, named with its file", () => {
    const results = [
      { passed: false, name: "password rules", nesting: 0, file: `${ROOT}/${files[0]}`, error: "ENOENT: no such file or directory" },
      pass(files[0], "another group"),
      pass(files[0], "inside it", 1),
      pass(files[1], "two"),
    ];
    assert.deepEqual(findProblems({ results, files, key }), [
      'tests/unit/a.test.mjs: the group or test "password rules" failed: ENOENT: no such file or directory',
    ]);
  });

  test("a failing test inside a group is a problem too", () => {
    const results = [
      { passed: false, name: "inside", nesting: 1, file: `${ROOT}/${files[0]}`, error: "Expected values to be strictly equal" },
      pass(files[1], "two"),
    ];
    const problems = findProblems({ results, files, key });
    assert.equal(problems[0], 'tests/unit/a.test.mjs: the test "inside" failed: Expected values to be strictly equal');
  });

  test("a file that registered no tests is a problem, as Node 22 and 24 report it", () => {
    const results = [pass(files[0], "one"), pass(files[1], "b.test.mjs")];
    assert.deepEqual(findProblems({ results, files, key }), ["tests/unit/b.test.mjs: no test ran from this file"]);
  });

  test("a file that registered no tests is a problem, as Node 20 reports it", () => {
    const results = [pass(files[0], "one"), pass(files[1], `${ROOT}/tests/unit/b.test.mjs`)];
    assert.deepEqual(findProblems({ results, files, key }), ["tests/unit/b.test.mjs: no test ran from this file"]);
  });

  test("a file with no result at all is a problem", () => {
    assert.deepEqual(findProblems({ results: [pass(files[0], "one")], files, key }), [
      "tests/unit/b.test.mjs: no test ran from this file",
    ]);
  });

  test("Windows paths are matched through the key, not as text", () => {
    const winKey = (path) => (/^[a-z]:/i.test(path) ? path : `C:\\repo\\frontend\\${path.split("/").join("\\")}`).toLowerCase();
    const results = [
      { passed: true, name: "one", nesting: 0, file: "C:\\repo\\frontend\\tests\\unit\\a.test.mjs", error: null },
      { passed: true, name: "two", nesting: 0, file: "c:\\repo\\frontend\\tests\\unit\\b.test.mjs", error: null },
    ];
    assert.deepEqual(findProblems({ results, files, key: winKey }), []);
  });
});
