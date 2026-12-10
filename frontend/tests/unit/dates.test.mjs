// One month spelling on every screen (NEW-P4B5-3, 9 Dec 2026).
//
// Browsers on ICU 72 and later spell September "Sept" in "en-IN" (seen live
// in Chrome 158), while the server's text, the PDFs and the weekly reports
// write "Sep". These tests hold every short date on screen to the same
// three letters, and keep any new "en-IN" short-month call from going
// around lib/dates.ts.
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import { SHORT_MONTHS, formatInIndia } from "../../.test-build/lib/dates.mjs";
import { formatPlannedDay } from "../../.test-build/lib/curriculumStudio.mjs";
import { lastActiveLabel } from "../../.test-build/lib/schools.mjs";
import { formatDateTime, formatDay } from "../../.test-build/lib/tracker.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");

describe("formatInIndia", () => {
  test("every month is three letters, September included", () => {
    const seen = SHORT_MONTHS.map((_, i) =>
      formatInIndia(new Date(2026, i, 14), { day: "numeric", month: "short", year: "numeric" }),
    );
    assert.deepEqual(seen, [
      "14 Jan 2026", "14 Feb 2026", "14 Mar 2026", "14 Apr 2026", "14 May 2026", "14 Jun 2026",
      "14 Jul 2026", "14 Aug 2026", "14 Sep 2026", "14 Oct 2026", "14 Nov 2026", "14 Dec 2026",
    ]);
  });

  test("without the year, and with a time", () => {
    assert.equal(formatInIndia(new Date(2026, 8, 14), { day: "numeric", month: "short" }), "14 Sep");
    const withTime = formatInIndia(new Date(2026, 8, 14, 15, 5), {
      day: "numeric", month: "short", hour: "numeric", minute: "2-digit",
    });
    // Everything but the month is Intl's own, so compare against it.
    const intl = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })
      .format(new Date(2026, 8, 14, 15, 5))
      .replace("Sept", "Sep");
    assert.equal(withTime, intl);
    assert.match(withTime, /^14 Sep, 3:05\s?pm$/i);
  });

  test("the month is read in the time zone asked for", () => {
    // 30 Sep 20:00 UTC is 1 Oct 01:30 in India.
    const moment = new Date("2026-09-30T20:00:00Z");
    assert.equal(formatInIndia(moment, { day: "numeric", month: "short", year: "numeric", timeZone: "Asia/Kolkata" }), "1 Oct 2026");
    assert.equal(formatInIndia(moment, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }), "30 Sep 2026");
  });

  test("nothing but the month word ever changes from Intl's own text", () => {
    const shapes = [
      { day: "numeric", month: "short" },
      { day: "numeric", month: "short", year: "numeric" },
      { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" },
      { day: "numeric", month: "short", year: "numeric", timeZone: "Asia/Kolkata" },
      { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" },
    ];
    for (const options of shapes) {
      for (let month = 0; month < 12; month += 1) {
        const date = new Date(Date.UTC(2026, month, 14, 9, 35));
        const intl = new Intl.DateTimeFormat("en-IN", options).format(date);
        assert.equal(formatInIndia(date, options), intl.replace("Sept", "Sep"), JSON.stringify({ options, month }));
      }
    }
  });

  test("an invalid date gives empty text, never a thrown error", () => {
    assert.equal(formatInIndia(new Date("not a date"), { day: "numeric", month: "short", year: "numeric" }), "");
    assert.equal(formatInIndia(new Date(Number.NaN), { day: "numeric", month: "long" }), "");
  });

  test("a long month is left as Intl writes it", () => {
    assert.equal(formatInIndia(new Date(2026, 8, 14), { day: "numeric", month: "long", year: "numeric" }), "14 September 2026");
  });
});

describe("the screens' own formatters say Sep", () => {
  test("tracker, Curriculum Studio and the schools list", () => {
    assert.equal(formatDay("2026-09-14"), "14 Sep");
    assert.match(formatDateTime("2026-09-14T09:35:00Z"), /Sep,/);
    assert.equal(formatPlannedDay("2026-09-14"), "14 Sep 2026");
    assert.equal(lastActiveLabel("2026-09-14T08:00:00Z", new Date("2026-12-09T08:00:00Z")), "14 Sep 2026");
  });
});

describe("no short month goes around lib/dates.ts", () => {
  const files = [];
  const walk = (dir) => {
    for (const name of readdirSync(dir)) {
      if (name === "node_modules" || name.startsWith(".")) continue;
      const path = join(dir, name);
      if (statSync(path).isDirectory()) walk(path);
      else if (/\.(ts|tsx)$/.test(name)) files.push(path);
    }
  };
  for (const top of ["app", "components", "lib", "types"]) walk(join(ROOT, top));

  test("every date with a short month goes through formatInIndia", () => {
    const offenders = [];
    for (const path of files) {
      const rel = relative(ROOT, path).replaceAll("\\", "/");
      if (rel === "lib/dates.ts") continue;
      const text = readFileSync(path, "utf8");
      // An Intl date formatter or toLocale*String call, with any locale
      // argument (a string, undefined, a variable), whose options ask for a
      // short month or a dateStyle (which also writes "Sept").
      const calls = text.matchAll(/(?:DateTimeFormat|toLocale(?:Date|Time)?String)\(\s*[^,()]*,\s*\{([^}]*)\}/g);
      for (const call of calls) {
        if (/month:\s*["']short["']|dateStyle/.test(call[1])) offenders.push(rel);
      }
    }
    assert.deepEqual(offenders, [], `Use formatInIndia from lib/dates.ts in: ${offenders.join(", ")}`);
  });

  test("the month list lives in one place", () => {
    const list = /\[\s*"Jan",\s*"Feb",\s*"Mar"/;
    const owners = files
      .filter((path) => list.test(readFileSync(path, "utf8")))
      .map((path) => relative(ROOT, path).replaceAll("\\", "/"));
    assert.deepEqual(owners, ["lib/dates.ts"]);
  });
});
