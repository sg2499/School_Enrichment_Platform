/**
 * A teacher's typed work is not thrown away when their session ends
 * (NEW-A007-1, Phase 3, 3 Dec 2026).
 *
 * Teachers now have an idle limit (2 hours) and a cap (12 hours). Most
 * teacher screens that save typed work -- mock marks and reviews, weekly
 * notes, report-card records and comments, building a mock paper, setting
 * work -- used to answer a session that had ended by sending the tab to the
 * sign-in page, which discards whatever was typed. So, in the teacher
 * workspace, one rule for every page:
 *
 *   - any request refused because the session has ended keeps the page
 *     where it is, and RoleShell shows the sign-in-again banner
 *     (components/SignInAgainBanner.tsx). Until R3-5 (4 Dec 2026) only a
 *     change did: a teacher back after the idle limit who first opened
 *     something to read (another child's report preview, say) was sent to
 *     the sign-in page, and what they had typed was gone;
 *   - once that has happened, later refusals on the same page do the same,
 *     so a reload after a failed save can't take the page away either;
 *   - the banner comes down when the same teacher is signed in again
 *     (useSessionReturn), and pressing Save again then works.
 *
 * A page opening (useProtectedPage's check) still goes to the sign-in page
 * as before: there is nothing typed on a page that has not opened yet. So
 * does any teacher page without RoleShell (choosing a password, say): the
 * banner lives in RoleShell, and without it the page would be left with no
 * way back in.
 * Pages that already handle this themselves (keepPageOnSessionEnd, such as
 * practice marking) are left to do so.
 */

export const TEACHER_SESSION_HELD_EVENT = "krama:teacher-session-held";
export const TEACHER_SESSION_BACK_EVENT = "krama:teacher-session-back";

let held = false;
// What the banner says: the server's own sentence (why the session ended:
// the idle limit, the 12-hour cap, a deactivation...) and whether the
// refused request was a change, which is then not saved.
let heldNotice: { message: string; wasChange: boolean; canSignIn: boolean } | null = null;
// How many RoleShells for the teacher workspace are on screen (one, in
// practice). The rule applies only while there is one to show the banner.
let shells = 0;

/** Called by RoleShell while it is on screen in the teacher workspace;
 *  returns the call that says it has gone. */
export function teacherShellMounted(): () => void {
  shells += 1;
  let gone = false;
  return () => {
    if (gone) return;
    gone = true;
    shells -= 1;
  };
}

export function isTeacherSessionHeld(): boolean {
  return held;
}

type HoldableRequest = {
  method?: string;
  pageSessionCheck?: boolean;
  onBehalfOfChange?: boolean;
};

/** Whether this refusal, in this workspace, keeps the page instead of
 *  going to the sign-in page. */
export function shouldHoldTeacherPage(role: string | null, config: HoldableRequest | undefined): boolean {
  if (role !== "TEACHER" || shells === 0 || !config || config.pageSessionCheck) return false;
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
 *  change was not saved". */
export function holdTeacherSession(message = "Your session has ended.", wasChange = false, canSignIn = true): void {
  heldNotice = {
    message: heldNotice?.message || message,
    wasChange: wasChange || Boolean(heldNotice?.wasChange),
    canSignIn: heldNotice ? heldNotice.canSignIn : canSignIn,
  };
  held = true;
  if (typeof window !== "undefined") window.dispatchEvent(new Event(TEACHER_SESSION_HELD_EVENT));
}

/** The banner's words while the page is held. A deactivated account, or one
 *  whose school is paused, cannot sign in again: it is offered the copy. */
export function teacherHoldNotice(): string {
  const why = heldNotice?.message?.trim() || "Your session has ended.";
  if (heldNotice && !heldNotice.canSignIn) {
    return heldNotice.wasChange
      ? `${why} Your last change was not saved. What you typed is still on this page, so you can copy it.`
      : `${why} What you typed is still on this page, so you can copy it.`;
  }
  return heldNotice?.wasChange
    ? `${why} Your last change was not saved. Keep this page open: what you typed is still here. Once you have signed in again in a new tab, press Save again.`
    : `${why} Keep this page open: what you typed is still here. Once you have signed in again in a new tab, carry on here.`;
}

export function releaseTeacherSession(): void {
  if (!held) return;
  held = false;
  heldNotice = null;
  if (typeof window !== "undefined") window.dispatchEvent(new Event(TEACHER_SESSION_BACK_EVENT));
}
