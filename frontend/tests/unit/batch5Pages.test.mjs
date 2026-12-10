/**
 * Phase 4 Batch 5 (9 Dec 2026): three small page fixes, pinned in the
 * source because each is one line a later edit could quietly undo.
 *
 * - A-044: the student's practice list prints dates as every other page
 *   does ("14 Sep 2026"), not in the device's own locale.
 * - A-045: on a phone, Weekly Reports is a stack of cards (#187); a long
 *   name wraps inside its card instead of running past the edge.
 * - security.txt (P4-D14): the role address as Contact and the production
 *   address as Canonical; no personal mailbox, no old vercel.app address.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const read = (path) => readFileSync(resolve(ROOT, path), "utf8");

describe("the practice list's dates (A-044)", () => {
  const page = read("app/student/practice/page.tsx");

  test("use the platform's format, through lib/dates.ts (\"14 Sep 2026\", NEW-P4B5-3)", () => {
    assert.match(page, /formatInIndia\(date, \{ day: "numeric", month: "short", year: "numeric" \}\)/);
  });

  test("never the device's own locale", () => {
    assert.doesNotMatch(page, /toLocaleDateString\(undefined/);
  });
});

describe("Weekly Reports on a phone (A-045)", () => {
  const screen = read("components/weeklyReports/WeeklyReports.tsx");

  test("the student's name wraps on a phone and stays on one line from sm up", () => {
    const cell = screen.match(/<TD className="([^"]*)">\s*<span className="font-semibold text-content">\s*\{s\.studentName\}/);
    assert.ok(cell, "the student name cell was not found");
    assert.equal(cell[1], "sm:whitespace-nowrap");
  });

  test("the table still becomes cards on a phone (no stack={false})", () => {
    const table = screen.match(/<Table\s[^>]*minWidth="56rem"[^>]*>/);
    assert.ok(table, "the Weekly Reports table was not found");
    assert.doesNotMatch(table[0], /stack=\{false\}/);
  });
});

describe("security.txt (P4-D14)", () => {
  const file = read("public/.well-known/security.txt");
  const field = (name) => file.split(/\r?\n/).filter((line) => line.startsWith(`${name}:`));

  test("names the role address as Contact", () => {
    assert.deepEqual(field("Contact"), ["Contact: mailto:security@zetta-metrics.com"]);
  });

  test("names the production address as Canonical", () => {
    assert.deepEqual(field("Canonical"), ["Canonical: https://krama.zetta-metrics.com/.well-known/security.txt"]);
  });

  test("holds no personal mailbox and no old vercel.app address", () => {
    assert.doesNotMatch(file, /gmail\.com|vercel\.app/);
  });

  test("still expires in the future", () => {
    const [line] = field("Expires");
    assert.ok(line, "no Expires field");
    assert.ok(new Date(line.slice("Expires:".length).trim()) > new Date());
  });
});
