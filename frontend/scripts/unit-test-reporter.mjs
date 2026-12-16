/**
 * A test reporter for scripts/run-unit-tests.mjs (A-032, 16 Dec 2026).
 *
 * It writes one line of JSON for every test or group that finishes: whether
 * it passed, its name, how deeply it is nested, and the file it came from.
 * The runner reads these lines after the run (scripts/unit-test-results.mjs)
 * and fails it if anything failed or if a test file gave no tests at all.
 *
 * Why. On Node 22, a group that throws while it is being set up is reported
 * as failed, its tests never run, and yet node --test exits 0: `npm test`
 * printed "fail 0" with five tests missing. The exit code cannot be trusted
 * on every Node version, so the runner checks the results itself. TAP output
 * would show the failure too, but it does not say which file a passing test
 * came from, and that is needed to notice a file that gave no tests.
 *
 * Node loads this module by its file URL (--test-reporter=<file URL>).
 */
export default async function* unitTestReporter(source) {
  for await (const event of source) {
    if (event.type !== "test:pass" && event.type !== "test:fail") continue;
    const { name, nesting, file, details } = event.data;
    yield `${JSON.stringify({
      passed: event.type === "test:pass",
      name,
      nesting,
      file: file ?? null,
      error: event.type === "test:fail" ? firstLine(details?.error) : null,
    })}\n`;
  }
}

function firstLine(error) {
  if (!error) return null;
  const cause = error.cause ?? error;
  const text = String(cause?.message ?? cause);
  return text.split("\n")[0].slice(0, 300);
}
