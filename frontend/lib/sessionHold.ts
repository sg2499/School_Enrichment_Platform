/**
 * Typed work is not thrown away when a session ends: in the teacher's and
 * the admins' workspaces, the page stays (NEW-A007-1, Phase 3, 3 Dec 2026,
 * for teachers; #297, Phase 6 Batch 4, 18 Dec 2026, for the School Admin and
 * the Super Admin).
 *
 * Teachers have an idle limit (2 hours) and a cap (12 hours); admins have
 * the 12-hour cap. Most screens that save typed work -- a teacher's mock
 * marks and reviews, weekly notes, report-card records and comments, a mock
 * paper being built; an admin's assessment scheme, report-card comments,
 * section notes, a person being added or corrected -- used to answer a
 * session that had ended by sending the tab to the sign-in page, which
 * discards whatever was typed. So, in these workspaces, one rule for every
 * page:
 *
 *   - any request refused because the session has ended keeps the page
 *     where it is, and RoleShell shows the sign-in-again banner
 *     (components/SignInAgainBanner.tsx) with the server's own sentence for
 *     why (the 12-hour limit, signed out from another tab, a deactivation).
 *     Until R3-5 (4 Dec 2026) only a change did: someone back after the idle
 *     limit who first opened something to read was sent to the sign-in
 *     page, and what they had typed was gone;
 *   - once that has happened, later refusals on the same page do the same,
 *     so a reload after a failed save can't take the page away either;
 *   - the banner comes down when the same person is signed in again
 *     (useSessionReturn), and trying again then works;
 *   - if somebody else has signed in on this browser meanwhile (R6-1,
 *     lib/pagePerson.ts), nothing on the page is saved as them: the server
 *     refuses it, and the banner says that instead.
 *
 * Not the student's workspace: a child's pages keep to A-007's rules, and
 * the ones holding unsaved work (a paper being sat, a practice attempt) keep
 * their own page (keepPageOnSessionEnd).
 *
 * A page opening (useProtectedPage's check) still goes to the sign-in page
 * as before: there is nothing typed on a page that has not opened yet. So
 * does any page without RoleShell (choosing a password, say): the banner
 * lives in RoleShell, and without it the page would be left with no way back
 * in. So does a sign-out the person chose (leavingOnPurpose): a refusal that
 * arrives while that page is on its way to sign-in must not tell them to
 * keep it open. Pages that already handle this themselves
 * (keepPageOnSessionEnd, such as written-answer marking) are left to do so.
 */

export const SESSION_HELD_EVENT = "krama:session-held";
export const SESSION_BACK_EVENT = "krama:session-back";

/** The workspaces whose pages stay when their session ends. */
const HOLDING_ROLES = new Set(["TEACHER", "ADMIN", "SUPER_ADMIN"]);

let held = false;
// What the banner says: the server's own sentence (why the session ended:
// the idle limit, the 12-hour cap, a deactivation...) and whether the
// refused request was a change, which is then not saved.
let heldNotice: { message: string; wasChange: boolean; canSignIn: boolean } | null = null;
// How many RoleShells for a holding workspace are on screen (one, in
// practice). One count for all of them: an admin page may name its shell
// ADMIN while the tab is the Super Admin's. The rule applies only while
// there is one to show the banner.
let shells = 0;
// Set when the person chose to sign out (Sign Out, a password change,
// signing this device or every device out); cleared when a page next opens
// signed in.
let leaving = false;

/** Does this workspace keep its pages when the session ends? */
export function holdsPages(role: string | null | undefined): boolean {
  return Boolean(role && HOLDING_ROLES.has(role));
}

/** Called by RoleShell while it is on screen in a holding workspace;
 *  returns the call that says it has gone. */
export function workspaceShellMounted(): () => void {
  shells += 1;
  let gone = false;
  return () => {
    if (gone) return;
    gone = true;
    shells -= 1;
  };
}

export function isSessionHeld(): boolean {
  return held;
}

type HoldableRequest = {
  method?: string;
  pageSessionCheck?: boolean;
  onBehalfOfChange?: boolean;
};

/** Whether this refusal, in this workspace, keeps the page instead of
 *  going to the sign-in page. */
export function shouldHoldPage(role: string | null, config: HoldableRequest | undefined): boolean {
  if (!holdsPages(role) || shells === 0 || leaving || !config || config.pageSessionCheck) return false;
  return true;
}

/** Whether a refused request was a change (so it was not saved). */
export function wasChangeRequest(config: HoldableRequest | undefined): boolean {
  const method = (config?.method || "get").toLowerCase();
  return (method !== "get" && method !== "head") || Boolean(config?.onBehalfOfChange);
}

/** `message` is the server's sentence for the refusal. A later refusal
 *  keeps the first reason (it is why the session ended; a later one only
 *  says the page is still signed out) and never takes back "your last
 *  change was not saved". One exception, `anotherPerson`: somebody else has
 *  signed in on this browser since the page was opened (R6-1). That is news,
 *  whatever ended the session before it, and it is why nothing here will
 *  save -- unless this page's own person cannot sign in again anyway, which
 *  still matters more to them. */
export function holdSession(
  message = "Your session has ended.",
  wasChange = false,
  canSignIn = true,
  anotherPerson = false,
): void {
  const keepFirst = heldNotice && !(anotherPerson && heldNotice.canSignIn);
  heldNotice = {
    message: (keepFirst && heldNotice?.message) || message,
    wasChange: wasChange || Boolean(heldNotice?.wasChange),
    canSignIn: heldNotice ? heldNotice.canSignIn : canSignIn,
  };
  held = true;
  if (typeof window !== "undefined") window.dispatchEvent(new Event(SESSION_HELD_EVENT));
}

/** The banner's words while the page is held. A deactivated account, or one
 *  whose school is paused, cannot sign in again: it is offered the copy. */
export function sessionHoldNotice(): string {
  const why = heldNotice?.message?.trim() || "Your session has ended.";
  if (heldNotice && !heldNotice.canSignIn) {
    return heldNotice.wasChange
      ? `${why} Your last change was not saved. What you typed is still on this page, so you can copy it.`
      : `${why} What you typed is still on this page, so you can copy it.`;
  }
  return heldNotice?.wasChange
    ? `${why} Your last change was not saved. Keep this page open: what you typed is still here. Once you have signed in again in a new tab, come back here and try that again.`
    : `${why} Keep this page open: what you typed is still here. Once you have signed in again in a new tab, carry on here.`;
}

export function releaseSessionHold(): void {
  if (!held) return;
  held = false;
  heldNotice = null;
  if (typeof window !== "undefined") window.dispatchEvent(new Event(SESSION_BACK_EVENT));
}

/** The person chose to sign out: from now until a page opens signed in
 *  again, a refusal goes to the sign-in page as it always did. Any hold
 *  already showing comes down, as they are leaving it. */
export function leavingOnPurpose(): void {
  leaving = true;
  releaseSessionHold();
}

/** A page has opened signed in (useProtectedPage): whatever this tab was
 *  holding for, or leaving for, is over. */
export function signedInAgain(): void {
  leaving = false;
  releaseSessionHold();
}

const TWO_FACTOR_ROLES = new Set(["ADMIN", "SUPER_ADMIN"]);

/** Signed in, and owing nothing that every save would be refused for until
 *  it is done (dependencies.py: a new password, and an admin's two-factor
 *  setup). useSessionReturn releases a held page only then. */
export function readyToSave(user: { role?: string | null; mustChangePassword?: boolean; twoFactorEnabled?: boolean }): boolean {
  if (user.mustChangePassword) return false;
  if (user.role && TWO_FACTOR_ROLES.has(user.role) && !user.twoFactorEnabled) return false;
  return true;
}
