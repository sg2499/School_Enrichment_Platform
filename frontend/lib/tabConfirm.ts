/**
 * "Is this you?" -- the check a student page makes when it opens in a tab
 * that has not yet been used by the student who is signed in (A-007,
 * 1 Dec 2026).
 *
 * School computers are shared. A child who closes the tab without signing
 * out leaves their session behind, and the next child can reopen the
 * dashboard from the browser's history. The server ends a student's session
 * after 30 minutes with nothing done in it (backend session_service.py,
 * STUDENT_IDLE_MINUTES); inside those 30 minutes, this is what the next
 * child sees first: the name and class of whoever is signed in, with a way
 * to sign that account out.
 *
 * It is a prompt, not a lock -- a child can still press Continue. The idle
 * limit is what actually ends the session.
 *
 * How "this tab" is known: a marker in sessionStorage, which belongs to one
 * tab and goes when the tab closes. Signing in on the sign-in page sets it,
 * so a child who has just signed in never sees the question; so does
 * answering it. A new tab, a new window or a browser opened again starts
 * without it. (Reopening a closed tab with Ctrl+Shift+T brings the marker
 * back too; the idle limit covers that.)
 *
 * Shows the name and class only, never the student code: the code is what
 * a child signs in with.
 *
 * No runtime imports, so the rules are unit-tested directly (see
 * scripts/run-unit-tests.mjs).
 */
import type { CurrentUser } from "@/types/auth";

const STORAGE_KEY = "school_enrichment_student_tab";

// Where the answer is kept when sessionStorage cannot be written (blocked,
// full): for as long as this page stays loaded. Without it, Yes, Continue
// would write nothing, the check would ask again, and the child would be
// stuck answering the same question. A full reload asks once more, which is
// the safe way round.
let confirmedInMemory: string | null = null;

function tabStorage(): Pick<Storage, "getItem" | "setItem" | "removeItem"> | null {
  try {
    return typeof sessionStorage === "undefined" ? null : sessionStorage;
  } catch {
    return null; // blocked storage
  }
}

/** True if this tab has already been used by this student. */
export function isTabConfirmed(userId: string): boolean {
  if (confirmedInMemory === userId) return true;
  const storage = tabStorage();
  if (!storage) return false;
  try {
    return storage.getItem(STORAGE_KEY) === userId;
  } catch {
    return false;
  }
}

/** Records that this student is the one using this tab. */
export function confirmTab(userId: string): void {
  confirmedInMemory = userId;
  const storage = tabStorage();
  if (!storage) return;
  try {
    storage.setItem(STORAGE_KEY, userId);
  } catch {
    // Storage full or blocked: the question is asked again on the next
    // page, which is the safe way round.
  }
}

/** Forgets who was using this tab (signing out). */
export function forgetTab(): void {
  confirmedInMemory = null;
  const storage = tabStorage();
  if (!storage) return;
  try {
    storage.removeItem(STORAGE_KEY);
  } catch {
    // nothing to forget
  }
}

/** Whether a page must ask "Is this you?" before it shows anything. Only
 *  students are asked: their accounts are the ones used on shared
 *  computers, and no other role's session ends on an idle limit. */
export function needsTabConfirmation(user: Pick<CurrentUser, "id" | "role">): boolean {
  return user.role === "STUDENT" && !isTabConfirmed(user.id);
}

/** "Class 5 A", or null when the account has no class on record. The same
 *  form the student dashboard uses. */
export function studentClassLabel(user: Pick<CurrentUser, "student">): string | null {
  const student = user.student;
  if (!student?.className) return null;
  return `Class ${student.className}${student.section ? ` ${student.section}` : ""}`;
}

function whoIsSignedIn(user: Pick<CurrentUser, "fullName" | "student">): string {
  const name = user.fullName?.trim() || "another student";
  const classLabel = studentClassLabel(user);
  return classLabel ? `${name}, ${classLabel}` : name;
}

/** The sentence under "Is this you?". */
export function tabConfirmMessage(user: Pick<CurrentUser, "fullName" | "student">): string {
  return `This computer is still signed in as ${whoIsSignedIn(user)}. If that's you, carry on. If it isn't, sign that account out and sign in as yourself.`;
}

/** What "Is this you?" says when Not Me, Sign Out did not work. Still names
 *  who is signed in, so the next try is made knowing whose account it is.
 *  `refused`: the server answered and said no, so the account is certainly
 *  still signed in. Otherwise no answer came, and the sign-out may or may
 *  not have happened -- the same split as Sign Out in RoleShell. */
export function signOutFailedMessage(
  problem: string,
  refused: boolean,
  user: Pick<CurrentUser, "fullName" | "student">,
): string {
  const who = whoIsSignedIn(user);
  return refused
    ? `${problem} This computer is still signed in as ${who}.`
    : `${problem} Until signing out works, treat this computer as still signed in as ${who}.`;
}
