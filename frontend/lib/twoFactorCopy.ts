/**
 * The sentences about two-factor recovery (NEW-P3-1, Phase 4 Batch 6,
 * 10 Dec 2026), in one place so each admin tier reads its own.
 *
 * A School Admin who has lost their phone has someone to turn to: a Super
 * Admin can reset their two-factor. A Super Admin is that someone, so theirs
 * says it is reset on the server. Both can move to a new phone themselves
 * while they still have a code to prove it with.
 */

export type AdminTier = "ADMIN" | "SUPER_ADMIN";

export function tierOf(role: string | null | undefined): AdminTier {
  return role === "SUPER_ADMIN" ? "SUPER_ADMIN" : "ADMIN";
}

/** The Security page's paragraph under "Your account is protected by an authenticator app". */
export const LOST_PHONE_PARAGRAPH: Record<AdminTier, string> = {
  ADMIN:
    "Two-factor authentication is required for every school admin account and can’t be turned off. Got a new phone? Use Move To A New Phone below. If you’ve lost both your authenticator app and your backup codes, your platform administrator can reset two-factor so you can set it up again.",
  SUPER_ADMIN:
    "Two-factor authentication is required for every Super Admin account and can’t be turned off. Got a new phone? Use Move To A New Phone below. If you lose both your authenticator app and your backup codes, two-factor can only be reset on the server itself, so keep your backup codes somewhere safe.",
};

/** Under the Move form's code field: what to do with no code to prove it. */
export const NO_CODE_LEFT: Record<AdminTier, string> = {
  ADMIN:
    "No authenticator and no backup codes left? Ask your platform administrator to reset your two-factor. You then set it up again at your next sign-in.",
  SUPER_ADMIN:
    "No authenticator and no backup codes left? Two-factor for a Super Admin is reset on the server, with scripts/reset_two_factor.py.",
};

/** The sign-in page, while a backup code is being typed: same for both tiers. */
export const BACKUP_CODE_SIGN_IN_HINT =
  "New phone? After you sign in, use Move To A New Phone on your Security page, with another backup code.";

/** Reset Two-Factor's dialog, read by a Super Admin about a School Admin. */
export function resetTwoFactorPoints(firstName: string): string[] {
  return [
    `${firstName}'s authenticator app and backup codes stop working straight away.`,
    "They are signed out on every device, and their password is replaced by a temporary one, shown to you once.",
    "At their next sign-in they choose their own password and set up two-factor again, as a new admin does.",
  ];
}

export const RESET_TWO_FACTOR_HANDOVER_WARNING =
  "Give the temporary password only to the admin themselves, through a phone number or email you already have on record. Never to whoever asked for the reset.";

/** The Reset Password dialog's line about two-factor, for a School Admin. */
export const RESET_PASSWORD_LEAVES_TWO_FACTOR =
  "They choose their own password the next time they sign in. Their two-factor setup is not changed; if they've lost their phone, use Reset Two-Factor instead.";

/**
 * Whether a "prove it's you" code is ready to send, or the sentence that
 * says what is missing (null when ready). Six digits for the authenticator;
 * anything typed for a backup code, which the server checks.
 */
export function secondFactorReady(value: string, useBackupCode: boolean): string | null {
  const trimmed = value.trim();
  if (useBackupCode) return trimmed ? null : "Enter one of your backup codes.";
  return /^\d{6}$/.test(trimmed) ? null : "Enter all six digits of the code your authenticator app is showing.";
}

/**
 * R4-2 (11 Dec 2026): a Super Admin's session alone never issues a working
 * password. Reset Password, Add a person, Add School, the School Setup
 * import, New Slips and a sign-in code change each ask a Super Admin for
 * their own code in the same dialog. Only a Super Admin sees these lines;
 * a School Admin in their own school is not asked.
 */
export const OWN_CODE_LABEL = "Your Own Code, From Your Authenticator App";

/** One line under the box, naming what is being issued. */
export function ownCodeReason(issues: string): string {
  return `This ${issues}, so it needs your own code too. A Super Admin session left open can't then be used to issue a password.`;
}
