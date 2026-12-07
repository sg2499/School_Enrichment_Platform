/**
 * Whether a page on screen is holding typed work after its session ended
 * (R3-3, 4 Dec 2026). The practice page, a mock paper being sat, practice
 * marking and the teacher workspace each keep the page and show a
 * sign-in-again banner (useSessionReturn); RoleShell's "Session Active" chip
 * used to stay green beside it. Each of those pages marks itself here while
 * it waits, and RoleShell shows "Signed Out" instead.
 */

export const PAGE_SIGNED_OUT_EVENT = "krama:page-signed-out";

let waiting = 0;

function announce(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(PAGE_SIGNED_OUT_EVENT));
}

/** Marks one page as waiting for its person to sign in again; returns the
 *  call that says it has stopped waiting. */
export function pageWaitingForSignIn(): () => void {
  waiting += 1;
  announce();
  let done = false;
  return () => {
    if (done) return;
    done = true;
    waiting -= 1;
    announce();
  };
}

export function anyPageWaitingForSignIn(): boolean {
  return waiting > 0;
}
