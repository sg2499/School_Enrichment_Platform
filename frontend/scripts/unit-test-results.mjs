/**
 * What scripts/run-unit-tests.mjs checks after the tests have run (A-032,
 * 16 Dec 2026). Kept free of the file system and of Node's test runner so
 * tests/unit/unitTestResults.test.mjs can feed it results directly.
 *
 * findProblems({ results, files, key }) returns one sentence per problem,
 * and an empty list when the run can be trusted:
 *  - results: the lines scripts/unit-test-reporter.mjs wrote, parsed
 *    ({ passed, name, nesting, file, error });
 *  - files: every test file the runner passed to node --test, as given
 *    (relative, forward slashes);
 *  - key: turns a path into something comparable. The runner resolves it to
 *    an absolute path (and lower-cases it on Windows), because Node reports
 *    a test's file as an absolute path with the platform's separators.
 *
 * A problem is:
 *  - anything that failed, a group included. A group that throws while it
 *    is being set up is reported only as its own failure; its tests never
 *    appear at all.
 *  - a test file that gave no test. Node reports a file that registered no
 *    tests as one passing entry named after the file itself (its full path
 *    on Node 20, its file name on Node 22 and 24), so that entry does not
 *    count as a test.
 */
export function findProblems({ results, files, key = (path) => path }) {
  const problems = [];
  const fileFor = new Map(files.map((file) => [key(file), file]));
  const realTests = new Map(files.map((file) => [file, 0]));

  for (const result of results) {
    const file = result.file ? fileFor.get(key(result.file)) ?? result.file : "(an unknown file)";
    if (!result.passed) {
      const why = result.error ? `: ${result.error}` : "";
      const what = result.nesting === 0 ? "the group or test" : "the test";
      problems.push(`${file}: ${what} "${result.name}" failed${why}`);
    }
    if (realTests.has(file) && !namesTheFile(result, file)) {
      realTests.set(file, realTests.get(file) + 1);
    }
  }

  for (const [file, count] of realTests) {
    if (count === 0) problems.push(`${file}: no test ran from this file`);
  }
  return problems;
}

/** Node's stand-in entry for a file that registered no tests. */
function namesTheFile(result, file) {
  if (result.nesting !== 0 || !result.file) return false;
  const name = String(result.name).split("\\").join("/");
  const reported = String(result.file).split("\\").join("/");
  const base = file.split("/").pop();
  return name === reported || name === file || name === base;
}
