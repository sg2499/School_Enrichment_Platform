/**
 * lib/teacherSections.ts -- deactivating a teacher who still teaches (#273).
 * What the dialog says, and that a refusal's details are checked before use.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { endClassesCopy, readHeldSections } from "../../.test-build/lib/teacherSections.mjs";

const TWO = [
  { id: "a1", label: "5A Mathematics", waitingPractice: 9, waitingPapers: 2 },
  { id: "b1", label: "7A Mathematics", waitingPractice: 5, waitingPapers: 0 },
];

describe("readHeldSections", () => {
  test("takes the server's list as it is", () => {
    assert.deepEqual(readHeldSections(TWO), TWO);
  });

  test("refuses anything not in the expected shape", () => {
    for (const bad of [null, undefined, "5A", [], [{ label: "5A Mathematics" }], [{ id: "x", label: "" }], [7]]) {
      assert.equal(readHeldSections(bad), null);
    }
  });

  test("a missing or odd count is read as none waiting", () => {
    assert.deepEqual(readHeldSections([{ id: "a", label: "5A Mathematics", waitingPractice: "3" }]), [
      { id: "a", label: "5A Mathematics", waitingPractice: 0, waitingPapers: 0 },
    ]);
    assert.equal(readHeldSections([{ id: "a", label: "5A Mathematics", waitingPapers: -2 }])[0].waitingPapers, 0);
  });
});

describe("endClassesCopy", () => {
  test("two classes, practice and papers waiting", () => {
    assert.deepEqual(endClassesCopy("Anita Rao", TWO), {
      lead: "5A Mathematics and 7A Mathematics will have no teacher until you assign one.",
      waiting: "14 practice attempts and 2 mock papers in these classes are still waiting for marks. The next teacher you assign marks them.",
      reactivation: "Reactivating Anita Rao later won't give them back.",
      confirm: "End Classes and Deactivate",
    });
  });

  test("one class, one paper waiting", () => {
    const copy = endClassesCopy("Joseph Thomas", [{ id: "c", label: "5C Mathematics", waitingPractice: 0, waitingPapers: 1 }]);
    assert.equal(copy.lead, "5C Mathematics will have no teacher until you assign one.");
    assert.equal(copy.waiting, "1 mock paper in this class is still waiting for marks. The next teacher you assign marks it.");
    assert.equal(copy.reactivation, "Reactivating Joseph Thomas later won't give it back.");
    assert.equal(copy.confirm, "End Class and Deactivate");
  });

  test("three classes are listed with commas, and nothing waiting says nothing", () => {
    const copy = endClassesCopy("Anita Rao", [
      { id: "1", label: "5A Mathematics", waitingPractice: 0, waitingPapers: 0 },
      { id: "2", label: "5B Mathematics", waitingPractice: 0, waitingPapers: 0 },
      { id: "3", label: "5C Mathematics", waitingPractice: 0, waitingPapers: 0 },
    ]);
    assert.equal(copy.lead, "5A Mathematics, 5B Mathematics and 5C Mathematics will have no teacher until you assign one.");
    assert.equal(copy.waiting, null);
  });

  test("one practice attempt alone is singular", () => {
    const copy = endClassesCopy("Anita Rao", [{ id: "1", label: "5A Mathematics", waitingPractice: 1, waitingPapers: 0 }]);
    assert.equal(copy.waiting, "1 practice attempt in this class is still waiting for marks. The next teacher you assign marks it.");
  });
});
