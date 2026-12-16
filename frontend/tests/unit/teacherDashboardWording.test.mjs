// NEW-R4C-1 (16 Dec 2026): the teacher dashboard's chapter row speaks to a
// teacher ("ready to teach"), never in Krama's own review wording.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const screen = readFileSync(new URL("../../app/teacher/dashboard/page.tsx", import.meta.url), "utf8");

test("the teacher dashboard never shows Krama's review wording", () => {
  assert.doesNotMatch(screen, /"Chapters reviewed and published"/);
  assert.doesNotMatch(screen, /the rest are back in review/);
  assert.doesNotMatch(screen, /in the calendar to review/);
});

test("the chapter row says which chapters are ready to teach", () => {
  assert.match(screen, /const readyTitle = "Chapters ready to teach";/);
  assert.match(screen, /chapters in the calendar are ready to teach; the others aren't open\./);
  assert.match(screen, /"Nothing in the calendar yet\."/);
});
