/**
 * R4-4 (11 Dec 2026). A teacher who still teaches a section, reading a week
 * of the last school year, is told why it is read-only, not "You no longer
 * teach this section" (which would be false).
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

const read = (path) => readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");
const flat = (text) => text.replace(/\s+/g, " ");

describe("Weekly Reports, last school year's week", () => {
  const screen = flat(read("components/weeklyReports/WeeklyReports.tsx"));

  test("says the week belongs to the last school year and who can withdraw it", () => {
    assert.match(
      screen,
      /data\.pastYear \? \( <p[^>]*> This week belongs to the last school year, so you can read its issued reports but not change or issue them\. If one needs withdrawing, your school admin can do it\. <\/p> \) : !data\.canChange \?/,
    );
  });

  test("an empty past week says nothing was issued then, not 'while you taught'", () => {
    assert.match(screen, /data\.pastYear \? "No reports were issued for this week in the last school year, so there are no pages to open\."/);
  });

  test("the week's type carries pastYear", () => {
    assert.match(read("types/weeklyReports.ts"), /pastYear\?: boolean;/);
  });
});
