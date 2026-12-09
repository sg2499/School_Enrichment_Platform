/**
 * A-049 (P4-D11): Mock Papers stays in every menu, but no screen promises a
 * paper that can't be built. Every mock pattern today is CBSE Class 5 (#266):
 * an ICSE teacher was shown New Paper and ten chapters "not approved yet",
 * and an ICSE child was told a paper would appear.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import { canBuildPapersFor, noPaperForStudent, paperCourseName, papersUnavailable } from "../../.test-build/lib/mockPapers.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const source = (path) => readFileSync(resolve(ROOT, path), "utf8");

const section = { canChange: true, canBuildPapers: true, boardCourseName: "CBSE Class 5 Mathematics" };

describe("who is offered New Paper", () => {
  test("the section's teacher, when its course has approved questions for papers", () => {
    assert.equal(canBuildPapersFor("TEACHER", section), true);
  });

  test("not where the course has none", () => {
    assert.equal(canBuildPapersFor("TEACHER", { ...section, canBuildPapers: false }), false);
  });

  test("not someone who may not change the section's papers, nor an admin", () => {
    assert.equal(canBuildPapersFor("TEACHER", { ...section, canChange: false }), false);
    assert.equal(canBuildPapersFor("ADMIN", section), false);
    assert.equal(canBuildPapersFor("TEACHER", null), false);
  });

  test("an older server that doesn't say: as before, so a CBSE teacher never loses New Paper in a deploy", () => {
    const { canBuildPapers: _gone, ...older } = section;
    assert.equal(canBuildPapersFor("TEACHER", older), true);
  });
});

describe("what the page says where no paper can be built", () => {
  test("names the course, and says what it means for each reader", () => {
    const teacher = papersUnavailable("TEACHER", "ICSE Class 5 Mathematics");
    const admin = papersUnavailable("ADMIN", "ICSE Class 5 Mathematics");
    assert.equal(teacher.title, "Mock Papers Not Available Yet");
    assert.equal(teacher.description, "Mock papers aren't available for ICSE Class 5 Mathematics yet, so there's no New Paper for this section.");
    assert.equal(admin.description, "Mock papers aren't available for ICSE Class 5 Mathematics yet, so this section's teacher can't build one.");
  });

  test("never mentions approval: a school doesn't see Krama's review (P4-D10)", () => {
    for (const role of ["TEACHER", "ADMIN"]) {
      assert.doesNotMatch(papersUnavailable(role, "X").description, /approv/i);
    }
  });

  test("the course is named with its class: a course's own name is only the subject", () => {
    assert.equal(paperCourseName({ classLevelCode: "5", boardCourseName: "Mathematics" }), "Class 5 Mathematics");
    assert.equal(paperCourseName({ classLevelCode: null, boardCourseName: "Mathematics" }), "Mathematics");
    assert.equal(paperCourseName({ classLevelCode: "5", boardCourseName: null }), null);
  });

  test("a course with no name still reads as a sentence", () => {
    assert.match(papersUnavailable("TEACHER", null).description, /for this subject yet/);
  });
});

describe("a student with no paper", () => {
  test("is told a paper will appear only where one can be set", () => {
    assert.deepEqual(noPaperForStudent(true), {
      title: "No Paper Yet", description: "When your teacher sets a mock paper for your class, it appears here.",
    });
    assert.deepEqual(noPaperForStudent(false), { title: "No Mock Papers", description: "There are no mock papers for your class." });
  });

  test("nothing in the title or the sentence hints at a paper to come, where none can", () => {
    const { title, description } = noPaperForStudent(false);
    assert.doesNotMatch(`${title} ${description}`, /\byet\b|when your teacher|appears here/i);
  });

  test("an older server that doesn't say: as before", () => {
    assert.deepEqual(noPaperForStudent(undefined), noPaperForStudent(true));
  });
});

describe("no screen promises what may not be there", () => {
  test("the Mock Papers pages and cards don't promise fresh questions or the board's format", () => {
    for (const path of ["components/mockPapers/MockPapers.tsx", "app/admin/dashboard/page.tsx", "app/student/dashboard/page.tsx"]) {
      const text = source(path);
      assert.doesNotMatch(text, /fresh (set of )?questions for every student/, path);
      assert.doesNotMatch(text, /Full-length practice papers in your board's format/, path);
    }
  });

  test("the pages use the rules above", () => {
    const page = source("components/mockPapers/MockPapers.tsx");
    assert.match(page, /canBuildPapersFor\(role, section\)/);
    assert.match(page, /papersUnavailable\(role, paperCourseName\(section\)\)/);
    assert.match(source("components/mockPapers/StudentPapers.tsx"), /noPaperForStudent\(/);
  });

  test("?new=1 on a section that can't build shows the section's papers, not an empty page", () => {
    const page = source("components/mockPapers/MockPapers.tsx");
    assert.match(page, /const building = url\.get\("new"\) === "1" && canBuild;/);
  });
});
