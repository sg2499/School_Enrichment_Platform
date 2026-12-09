/**
 * lib/assignPractice.ts and the Assign Practice page (#263, P4-D12).
 *
 * Seen live 23 Nov 2026: a teacher with only section 5A was offered
 * "Exponents (Class 7)" with no section to send it to. The server only ever
 * accepts practice from a chapter for a section of the chapter's own course
 * that the teacher holds now (routes_learning.py, teacher_may_currently_act_on),
 * so the page offers exactly that, and nothing it would refuse.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import { assignableMappings, chapterCourseId, sectionsForChapter } from "../../.test-build/lib/assignPractice.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const PAGE = readFileSync(resolve(ROOT, "app/teacher/assign/page.tsx"), "utf8");

const FIVE = "course-cbse-5";
const SEVEN = "course-cbse-7";
const fiveA = { id: "s1", classLevelCode: "5", section: "A", boardCourseId: FIVE };
const fiveB = { id: "s2", classLevelCode: "5", section: "B", boardCourseId: FIVE };
const fractions = { id: "m1", chapterId: "c1", className: "5", boardCourseId: FIVE, chapterBoardCourseId: FIVE };
const exponents = { id: "m2", chapterId: "c2", className: "7", boardCourseId: SEVEN, chapterBoardCourseId: SEVEN };

describe("which chapters a teacher is offered", () => {
  test("a teacher of 5A only is not offered a Class 7 chapter (#263, seen live)", () => {
    assert.deepEqual(assignableMappings([fractions, exponents], [fiveA]).map((m) => m.id), ["m1"]);
  });

  test("a teacher with no sections is offered nothing", () => {
    assert.deepEqual(assignableMappings([fractions, exponents], []), []);
  });

  test("a section whose class the platform doesn't know can't be sent practice, so it offers nothing", () => {
    assert.deepEqual(assignableMappings([fractions], [{ ...fiveA, classLevelCode: null }]), []);
  });
});

describe("which sections a chapter can go to", () => {
  test("every section of the chapter's own course the teacher holds", () => {
    assert.deepEqual(sectionsForChapter(fractions, [fiveA, fiveB]).map((s) => s.id), ["s1", "s2"]);
    assert.deepEqual(sectionsForChapter(exponents, [fiveA, fiveB]), []);
    assert.deepEqual(sectionsForChapter(undefined, [fiveA]), []);
  });

  test("the chapter's own course decides, not the calendar entry's: the server checks the chapter's", () => {
    // A Class 7 chapter placed on the Class 5 calendar is still a Class 7
    // course's chapter; a teacher of 5A would be refused it.
    const misplaced = { ...exponents, className: "5", boardCourseId: FIVE };
    assert.equal(chapterCourseId(misplaced), SEVEN);
    assert.deepEqual(sectionsForChapter(misplaced, [fiveA]), []);
  });

  test("an older server that doesn't send the chapter's course: the entry's course is used", () => {
    const { chapterBoardCourseId: _gone, ...older } = fractions;
    assert.equal(chapterCourseId(older), FIVE);
    assert.deepEqual(sectionsForChapter(older, [fiveA]).map((s) => s.id), ["s1"]);
  });
});

describe("the Assign Practice page", () => {
  test("the Chapter list is the chapters the teacher can assign, not the whole calendar", () => {
    assert.match(PAGE, /assignableMappings\(/);
    assert.doesNotMatch(PAGE, /\{mappings\.map\(\(mapping\) => \(\s*<option/, "the Chapter list still shows every calendar entry");
  });

  test("once a chapter is chosen, only its sections are offered", () => {
    assert.match(PAGE, /\(selectedChapterId \? chapterSections : sections\)\.map\(/);
  });

  test("no warning promises a class mismatch the server would refuse", () => {
    assert.doesNotMatch(PAGE, /You can still assign it/);
    assert.doesNotMatch(PAGE, /classMismatch/);
  });

  test("a chapter change drops a section the new chapter can't go to, and its chosen students", () => {
    const start = PAGE.indexOf("function handleChapterChange(");
    const body = PAGE.slice(start, PAGE.indexOf("\n  }\n", start));
    assert.match(body, /candidates\.some\(\(s\) => s\.id === selectedSectionId\)/);
  });

  test("a teacher whose classes have no published chapter is told so, by name of who to ask", () => {
    assert.match(PAGE, /None of the published chapters in your school.s calendar is for a class and subject you teach/);
  });
});
