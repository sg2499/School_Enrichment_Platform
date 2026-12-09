/**
 * Who is signing in, as far as the sign-in page can tell (3 Oct 2026, UI
 * revamp Phase B, slice 3).
 *
 * The sign-in page serves three kinds of people and, before this, spoke to
 * none of them: one label ("Email, Phone, or Code"), one help line that
 * named a "school coordinator" who does not exist in the product. The page
 * now asks which they are and speaks to that person.
 *
 * Only the person answers it, by pressing Student, Teacher or Admin (or
 * the "Switch To" button the server's refusal offers). Before anything is
 * pressed the page may open on the way in a session ended on
 * (wayInForPath), or the one used here last. Only the role is remembered,
 * never the identifier: a shared lab computer that remembers "a student
 * signed in here" has learned nothing about anyone.
 *
 * Nothing typed in the boxes ever moves the choice (NEW-SIGNIN-1, 9 Dec
 * 2026). Until then the page read the first four characters -- STU- or
 * TCH- -- and moved the card to match. Two things made that wrong. Each
 * school chooses its own codes (#274), so a code's shape says nothing
 * about who someone is. And Chrome hands a saved sign-in to the page only
 * at the first click or key anywhere on it, so the card moved by itself at
 * no fixed moment, after the person had chosen. Shailesh: "once a user
 * selects a role tab it should never remove the user from their selected
 * tab".
 *
 * Each way in takes only its own kind of account. The choice is sent with
 * the sign-in, and the server refuses right details on the wrong one,
 * naming the right one (backend/app/services/auth_service.py, login), so
 * the page can offer to switch. It says so only after the password has
 * been checked: nothing is ever looked up from the identifier alone --
 * "which role is this identifier" would tell anyone which identifiers
 * exist -- and that refusal never counts towards a lockout.
 *
 * No runtime imports, so it is unit-tested directly (scripts/run-unit-tests.mjs).
 */

/** The three ways in. Admin covers school admins and the platform's own
 *  super admins: they sign in the same way (email, then a two-factor code). */
export type SignInRole = "STUDENT" | "TEACHER" | "ADMIN";

export const SIGN_IN_ROLES: SignInRole[] = ["STUDENT", "TEACHER", "ADMIN"];

/** Shown when nothing has been typed and nothing is remembered: students are
 *  by far the most numerous people who ever see this page. */
export const DEFAULT_SIGN_IN_ROLE: SignInRole = "STUDENT";

/**
 * The way in an address inside the product belongs to ("/teacher/tracker"
 * is Teacher's), or null for anything else. Used when a session ends: the
 * page the person was on says which way in they need, which the last one
 * used on this browser may not (a student signed in at the next tab).
 */
export function wayInForPath(path: string | null | undefined): SignInRole | null {
  if (typeof path !== "string") return null;
  if (path.startsWith("/student/")) return "STUDENT";
  if (path.startsWith("/teacher/")) return "TEACHER";
  if (path.startsWith("/admin/")) return "ADMIN";
  return null;
}

/**
 * The way in the server names when it refuses right details on the wrong
 * one, or null for anything that is not one of the three. The value arrives
 * from outside this program, so it is checked rather than trusted.
 */
export function wayInFromServer(value: unknown): SignInRole | null {
  return value === "STUDENT" || value === "TEACHER" || value === "ADMIN" ? value : null;
}

/** A signed-in account's real role, as one of the three ways in. */
export function signInRoleForAccount(role: string | null | undefined): SignInRole | null {
  if (role === "STUDENT" || role === "TEACHER") return role;
  if (role === "ADMIN" || role === "SUPER_ADMIN") return "ADMIN";
  return null;
}

const STORAGE_KEY = "school_enrichment_last_sign_in_role";

type StorageLike = Pick<Storage, "getItem" | "setItem">;

function storage(): StorageLike | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    // Storage can be switched off entirely (some locked-down school
    // browsers). Then nothing is remembered, which is the safe failure.
    return null;
  }
}

/** Remembers which way in was used on this browser. The role only. */
export function rememberSignInRole(role: string | null | undefined, store: StorageLike | null = storage()): void {
  const signInRole = signInRoleForAccount(role);
  if (!signInRole || !store) return;
  try {
    store.setItem(STORAGE_KEY, signInRole);
  } catch {
    // Full or blocked storage: not remembering is fine.
  }
}

/** The way in last used on this browser, or null. Anything that is not one
 *  of the three (an old or tampered value) counts as nothing. */
export function rememberedSignInRole(store: StorageLike | null = storage()): SignInRole | null {
  if (!store) return null;
  try {
    return signInRoleForAccount(store.getItem(STORAGE_KEY));
  } catch {
    return null;
  }
}
