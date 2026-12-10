/**
 * Two-factor recovery (NEW-P3-1, Phase 4 Batch 6, 10 Dec 2026): Move To A
 * New Phone, Reset Two-Factor, Regenerate Backup Codes with a code, and the
 * sentences each admin tier reads.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

import {
  BACKUP_CODE_SIGN_IN_HINT,
  LOST_PHONE_PARAGRAPH,
  NO_CODE_LEFT,
  RESET_PASSWORD_LEAVES_TWO_FACTOR,
  RESET_TWO_FACTOR_HANDOVER_WARNING,
  resetTwoFactorPoints,
  secondFactorReady,
  tierOf,
} from "../../.test-build/lib/twoFactorCopy.mjs";
import { credentialsText } from "../../.test-build/lib/schools.mjs";

const read = (path) => readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");

describe("each admin tier reads its own way back", () => {
  test("a School Admin is sent to the platform administrator; a Super Admin to the server", () => {
    assert.match(LOST_PHONE_PARAGRAPH.ADMIN, /platform administrator can reset two-factor/);
    assert.doesNotMatch(LOST_PHONE_PARAGRAPH.SUPER_ADMIN, /platform administrator/);
    assert.match(LOST_PHONE_PARAGRAPH.SUPER_ADMIN, /on the server/);
    assert.match(NO_CODE_LEFT.ADMIN, /platform administrator/);
    assert.match(NO_CODE_LEFT.SUPER_ADMIN, /reset_two_factor\.py/);
  });

  test("both tiers are told about Move To A New Phone", () => {
    for (const tier of ["ADMIN", "SUPER_ADMIN"]) assert.match(LOST_PHONE_PARAGRAPH[tier], /Move To A New Phone/);
    assert.match(BACKUP_CODE_SIGN_IN_HINT, /Move To A New Phone/);
    // True even when this was the last backup code: the move needs another.
    assert.match(BACKUP_CODE_SIGN_IN_HINT, /another backup code/);
  });

  test("tierOf reads anything but a Super Admin as a School Admin", () => {
    assert.equal(tierOf("SUPER_ADMIN"), "SUPER_ADMIN");
    assert.equal(tierOf("ADMIN"), "ADMIN");
    assert.equal(tierOf(undefined), "ADMIN");
  });

  test("no sentence carries a placeholder or a raw code", () => {
    const all = [
      ...Object.values(LOST_PHONE_PARAGRAPH),
      ...Object.values(NO_CODE_LEFT),
      BACKUP_CODE_SIGN_IN_HINT,
      RESET_TWO_FACTOR_HANDOVER_WARNING,
      RESET_PASSWORD_LEAVES_TWO_FACTOR,
      ...resetTwoFactorPoints("Neha"),
    ];
    for (const sentence of all) assert.doesNotMatch(sentence, /[<>{}]|undefined|null|TWO_FACTOR_|_CODE/);
  });
});

describe("Reset Two-Factor's words", () => {
  test("says what happens, by name, and who to hand the password to", () => {
    const points = resetTwoFactorPoints("Neha");
    assert.match(points[0], /^Neha's authenticator app and backup codes stop working/);
    assert.ok(points.some((p) => /temporary/.test(p)));
    assert.ok(points.some((p) => /set up two-factor again/.test(p)));
    assert.match(RESET_TWO_FACTOR_HANDOVER_WARNING, /already have on record/);
    assert.match(RESET_TWO_FACTOR_HANDOVER_WARNING, /Never to whoever asked/);
  });

  test("Reset Password points at Reset Two-Factor for a lost phone", () => {
    assert.match(RESET_PASSWORD_LEAVES_TWO_FACTOR, /Reset Two-Factor/);
  });

  test("the copied sign-in details say temporary and again after a reset", () => {
    const admin = { fullName: "Neha Banerjee", email: "neha@example.com", initialPassword: "Abc-123-xyz" };
    const reset = credentialsText(admin, "ABC Public School", "krama.example/login", true);
    assert.match(reset, /Temporary password: Abc-123-xyz/);
    assert.match(reset, /set up two-factor sign-in again/);
    const created = credentialsText(admin, "ABC Public School", "krama.example/login");
    assert.match(created, /First password: Abc-123-xyz/);
    assert.doesNotMatch(created, /again/);
  });
});

describe("secondFactorReady", () => {
  test("six digits, or any backup code", () => {
    assert.equal(secondFactorReady("123456", false), null);
    assert.equal(secondFactorReady(" 123456 ", false), null);
    assert.match(secondFactorReady("12345", false), /all six digits/);
    assert.match(secondFactorReady("12a456", false), /all six digits/);
    assert.equal(secondFactorReady("a1b2c3d4-e5f6", true), null);
    assert.match(secondFactorReady("  ", true), /backup codes/);
  });
});

describe("the screens use them", () => {
  const security = read("app/admin/security/page.tsx");
  const move = read("components/security/MoveToNewPhone.tsx");
  const roster = read("components/school/PeopleRoster.tsx");
  const dialog = read("components/school/ResetTwoFactorDialog.tsx");
  const school = read("app/admin/schools/[id]/page.tsx");
  const login = read("app/login/page.tsx");

  test("the Security page offers the move, and regenerate sends a code", () => {
    assert.match(security, /Move To A New Phone/);
    assert.match(security, /<MoveToNewPhone/);
    assert.match(security, /"\/auth\/2fa\/backup-codes\/regenerate", \{\s*password: regenPassword,\s*code: regenProof\.trim\(\),/);
    assert.match(security, /LOST_PHONE_PARAGRAPH\[/);
    // The old School Admin sentence, which named nobody's power to help, is gone.
    assert.doesNotMatch(security, /contact your platform administrator\."/);
  });

  test("the move goes start, then confirm with the ticket, then the new backup codes", () => {
    assert.match(move, /"\/auth\/2fa\/move\/start", \{ password, code: proof\.trim\(\) \}/);
    assert.match(move, /"\/auth\/2fa\/move\/confirm", \{\s*moveToken: started\.moveToken,/);
    assert.match(move, /<BackupCodesPanel codes=\{codes\}/);
    assert.match(move, /described\.code === "MOVE_EXPIRED"/);
    assert.match(move, /NO_CODE_LEFT\[tier\]/);
  });

  test("Reset Two-Factor: Super Admin only, School Admins with two-factor on only, own code sent", () => {
    assert.match(roster, /onResetTwoFactor=\{isPlatformAdmin \? /);
    assert.match(roster, /onResetTwoFactor && person\.role === "ADMIN" && person\.isActive && person\.twoFactor/);
    assert.match(dialog, /`\/roster\/people\/\$\{target\.id\}\/reset-two-factor`, \{\s*code: code\.trim\(\),/);
    assert.match(school, /a\.isActive && a\.twoFactor \?/);
    assert.match(school, /<ResetTwoFactorDialog/);
    assert.match(school, /twoFactorReset\s*\n\s*onDone/);
  });

  test("labels are Title Case", () => {
    for (const label of ["Move To A New Phone", "Confirm New Phone", "Reset Two-Factor"]) {
      assert.ok(move.includes(label) || security.includes(label) || dialog.includes(label), label);
    }
  });

  test("the sign-in page shows the hint only while a backup code is being typed", () => {
    assert.match(login, /\{useBackupCode \? \(\s*<p[^>]*>\{BACKUP_CODE_SIGN_IN_HINT\}<\/p>\s*\) : null\}/);
  });
});
