/**
 * R4-2 (Phase 4 re-audit), widened by Shailesh on 11 Dec 2026: a Super
 * Admin's session alone never issues a working password. Each of the six
 * doors that issues one asks a Super Admin for their own code in the same
 * dialog (seven screens: Add a School Admin has two). A School Admin in
 * their own school is not asked.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

import { OWN_CODE_LABEL, ownCodeReason } from "../../.test-build/lib/twoFactorCopy.mjs";

const read = (path) => readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");

describe("the words", () => {
  test("the box is labelled as the Super Admin's own code, in Title Case", () => {
    assert.equal(OWN_CODE_LABEL, "Your Own Code, From Your Authenticator App");
  });
  test("the reason names what is issued and why the code is asked", () => {
    assert.equal(
      ownCodeReason("gives a new password"),
      "This gives a new password, so it needs your own code too. A Super Admin session left open can't then be used to issue a password.",
    );
  });
});

describe("every screen that issues a password asks a Super Admin for their own code", () => {
  const screens = {
    "Reset Password and Add a person": ["components/school/PeopleRoster.tsx", 2],
    "Add a School Admin on the school's page": ["app/admin/schools/[id]/page.tsx", 1],
    "Add School": ["app/admin/schools/page.tsx", 1],
    "the import and New Slips": ["components/school/SchoolSetup.tsx", 2],
    "a sign-in code change in Edit": ["components/school/EditPersonDialog.tsx", 1],
  };
  for (const [what, [path, fields]] of Object.entries(screens)) {
    test(what, () => {
      const source = read(path);
      assert.equal((source.match(/<OwnCodeField\b/g) ?? []).length, fields, `${path}: one box per door`);
      assert.match(source, /ownCode/, `${path}: the code is sent`);
      assert.match(source, /\.check\(\)/, `${path}: an empty box is caught before sending`);
      assert.match(source, /\.clear\(\)/, `${path}: a refused code is emptied`);
    });
  }

  test("a School Admin is not asked: the box shows only for a Super Admin", () => {
    assert.match(read("components/school/PeopleRoster.tsx"), /useOwnCode\(isPlatformAdmin\)/);
    assert.match(read("components/school/SchoolSetup.tsx"), /useOwnCode\(schoolId !== undefined\)/);
    assert.match(read("components/school/EditPersonDialog.tsx"), /useOwnCode\(isSuperAdmin && changingCode\)/);
    assert.match(read("components/security/OwnCodeField.tsx"), /if \(!ownCode\.asked\) return null;/);
  });

  test("a School Admin's Reset Password still sends no body", () => {
    assert.match(read("components/school/PeopleRoster.tsx"), /ownCode === undefined \? undefined : \{ ownCode \}/);
  });
});
