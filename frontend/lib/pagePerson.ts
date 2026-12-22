/**
 * Who this page was opened for (R6-1, Phase 6 re-audit, 22 Dec 2026).
 *
 * One browser holds one session per role. When a second teacher signs in on
 * it, their session takes the first one's place, and a page the first one
 * left open used to carry on as the second: settings typed by one admin
 * were saved, and logged, under the other's name. Since a page now stays on
 * screen when its session ends (lib/sessionHold.ts), that page is easier to
 * leave behind.
 *
 * So the page names the person it was opened for with every request
 * (X-Page-User, lib/api.ts), and the server refuses it when the session it
 * holds for that role is someone else's (backend/app/dependencies.py). This
 * grants nothing: the cookie alone still decides who is asking.
 *
 * Kept in this page's own memory and nowhere else. The stored profile
 * (lib/auth.ts) is shared by every tab, so the second person's sign-in
 * replaces it, which is exactly the moment this has to remember the first.
 * One id per role, because that is how the sessions are kept.
 *
 * Set from the server's own answers: the check a page makes when it opens,
 * and a sign-in in this tab (setSession). Forgotten when the sign-in page
 * opens: moving there from a workspace does not reload the page, and the
 * next person's first steps must not be sent in the last one's name.
 *
 * No runtime imports, so the rules are unit-tested directly.
 */
export const PAGE_USER_HEADER = "X-Page-User";

const openedFor = new Map<string, string>();

/** This page is now this person's. */
export function pageOpenedFor(user: { id?: string | null; role?: string | null } | null | undefined): void {
  if (user?.id && user.role) openedFor.set(user.role, user.id);
}

/** The id this page was opened for in this role, if it is known. */
export function pagePersonFor(role: string | null | undefined): string | null {
  return (role && openedFor.get(role)) || null;
}

/** The sign-in page has opened: nobody's page any more. */
export function forgetPagePerson(): void {
  openedFor.clear();
}

/**
 * Whether a profile stored on this browser belongs to someone other than
 * the person this page was opened for. A page left behind that signs out,
 * or finds it is signed out, must not clear away the profile of whoever is
 * signed in now. False when either is unknown.
 */
export function isSomeoneElses(role: string | null | undefined, storedId: string | null | undefined): boolean {
  const mine = pagePersonFor(role);
  return Boolean(mine && storedId && storedId !== mine);
}

/**
 * The person to name with a request, or null to name nobody: when it is not
 * known, or when the request asks who is signed in now (a page opening, or
 * a held page looking for its own person's return), to which "someone
 * else" is a proper answer and not a refusal.
 */
export function personToName(
  role: string | null | undefined,
  request: { pageSessionCheck?: boolean; asksWhoIsSignedIn?: boolean },
): string | null {
  if (request.pageSessionCheck || request.asksWhoIsSignedIn) return null;
  return pagePersonFor(role);
}
