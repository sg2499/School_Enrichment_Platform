/**
 * Which admin an /admin tab belongs to (NEW-R3S1-1, 7 Dec 2026).
 *
 * A school admin and a Super Admin both work under /admin, so the URL can't
 * say which one a tab is. The tab remembers it (sessionStorage) from the
 * sign-in that happened in it. A tab opened fresh -- a typed address, a
 * bookmark -- has no such memory, and used to name itself ADMIN while the
 * server quietly answered it from whichever admin's session it found. The
 * server no longer does that (a page is answered from its own role's session
 * only), so the tab works it out here instead:
 *
 * 1. what this tab remembers;
 * 2. otherwise, if only one of the two admins is signed in on this browser,
 *    that one;
 * 3. otherwise (both, or neither), the admin who was active most recently;
 * 4. otherwise ADMIN.
 *
 * Steps 2 to 4 are a guess: a stored profile can outlive its session (one
 * that reached its 12-hour limit with its tab closed). So a guess is never
 * remembered. The page's opening check pins the tab once the server answers
 * (lib/auth.ts setSession), and if the guess is refused as not signed in it
 * asks once as the other admin (useProtectedPage).
 *
 * None of this grants anything: the server still checks the named role's own
 * session, and a wrong guess only means the page is told it isn't signed in.
 */
export type AdminVariant = "ADMIN" | "SUPER_ADMIN";

export interface AdminVariantFacts {
  /** What this tab remembers, if anything. */
  tabRemembers: string | null;
  /** Whether a school admin's profile is stored on this browser. */
  schoolAdminStored: boolean;
  /** Whether a Super Admin's profile is stored on this browser. */
  superAdminStored: boolean;
  /** The role most recently active on this browser, if any. */
  lastActiveRole: string | null;
}

export function chooseAdminVariant(facts: AdminVariantFacts): { variant: AdminVariant; guessed: boolean } {
  if (facts.tabRemembers === "SUPER_ADMIN" || facts.tabRemembers === "ADMIN") {
    return { variant: facts.tabRemembers, guessed: false };
  }
  if (facts.superAdminStored !== facts.schoolAdminStored) {
    return { variant: facts.superAdminStored ? "SUPER_ADMIN" : "ADMIN", guessed: true };
  }
  if (facts.lastActiveRole === "SUPER_ADMIN" || facts.lastActiveRole === "ADMIN") {
    return { variant: facts.lastActiveRole, guessed: true };
  }
  return { variant: "ADMIN", guessed: true };
}

/** The other admin, for the one second try. */
export function otherAdminVariant(variant: AdminVariant): AdminVariant {
  return variant === "ADMIN" ? "SUPER_ADMIN" : "ADMIN";
}
