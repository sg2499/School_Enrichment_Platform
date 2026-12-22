/**
 * Correcting a person on People (A-039, NEW-P3-5; Phase 4 Batch 2, 8 Dec 2026).
 *
 * What the Edit dialog sends, and the sentences it and the page show. Kept
 * free of React so it is unit-tested (tests/unit/personEdit.test.mjs).
 * Backend: routes_roster.edit_person, services/person_edit_service.py.
 */

export type EditRole = "ADMIN" | "TEACHER" | "STUDENT";

export interface EditablePerson {
  role: EditRole;
  fullName: string;
  code: string | null;
  className?: string | null;
  section?: string | null;
  rollNumber?: string | null;
  neverSignedIn?: boolean;
  /** A teacher's email and mobile, which sign them in (#290). */
  email?: string | null;
  mobile?: string | null;
}

export interface EditForm {
  fullName: string;
  className: string;
  section: string;
  rollNumber: string;
  code: string;
  email: string;
  mobile: string;
}

export interface EditBody {
  fullName?: string;
  className?: string;
  section?: string;
  rollNumber?: string;
  code?: string;
  /** A teacher's only. "" clears it. */
  email?: string;
  mobile?: string;
}

/** What PATCH /roster/people/{id} answers. */
export interface EditResult {
  /** The person as the People list gives them, after the save. */
  person?: { code: string | null; email: string | null; mobile?: string | null };
  changed: string[];
  moved: {
    from: string;
    to: string;
    practiceRemoved: number;
    practiceAdded: number;
    papersRemoved: number;
  } | null;
  signIn: { signInWith: string; temporaryPassword: string } | null;
}

const squash = (text: string | null | undefined) => (text ?? "").split(/\s+/).filter(Boolean).join(" ");
const upper = (text: string | null | undefined) => (text ?? "").trim().toUpperCase();

export function formOf(person: EditablePerson): EditForm {
  return {
    fullName: person.fullName,
    className: person.className ?? "",
    section: person.section ?? "",
    rollNumber: person.rollNumber ?? "",
    code: person.code ?? "",
    email: person.email ?? "",
    mobile: person.mobile ?? "",
  };
}

/** A mobile as the server stores one, so "+91 98765 43210" typed over
 *  9876543210 is no change (school_setup_service.normal_mobile). Anything
 *  else is returned as typed, for the server to refuse. */
export function normalMobile(text: string | null | undefined): string {
  let digits = (text ?? "").replace(/[\s()-]/g, "");
  if (digits.startsWith("+91")) digits = digits.slice(3);
  else if (digits.startsWith("91") && digits.length === 12) digits = digits.slice(2);
  else if (digits.startsWith("0") && digits.length === 11) digits = digits.slice(1);
  return digits;
}

const normalEmail = (text: string | null | undefined) => (text ?? "").trim().toLowerCase();

/** May this person's code be changed? Only before they first sign in (D13). */
export function codeEditable(person: EditablePerson): boolean {
  return person.role !== "ADMIN" && Boolean(person.neverSignedIn);
}

/** Only what differs from the person as listed, or null when nothing does. */
export function editBody(person: EditablePerson, form: EditForm): EditBody | null {
  const body: EditBody = {};
  if (squash(form.fullName) !== squash(person.fullName)) body.fullName = form.fullName;
  if (person.role === "STUDENT") {
    const classChanged = form.className.trim() !== (person.className ?? "").trim();
    const sectionChanged = upper(form.section) !== upper(person.section);
    if (classChanged || sectionChanged) {
      // Both together: the server checks them as one place.
      body.className = form.className;
      body.section = form.section;
    }
    if (form.rollNumber.trim() !== (person.rollNumber ?? "").trim()) body.rollNumber = form.rollNumber.trim();
  }
  if (codeEditable(person) && upper(form.code) !== upper(person.code)) body.code = form.code;
  if (person.role === "TEACHER") {
    if (normalEmail(form.email) !== normalEmail(person.email)) body.email = form.email.trim();
    if (normalMobile(form.mobile) !== normalMobile(person.mobile)) body.mobile = form.mobile.trim();
  }
  return Object.keys(body).length ? body : null;
}

/** "5A", as the setup screens write a section. */
export function placeOf(className: string | null | undefined, section: string | null | undefined): string {
  return `${(className ?? "").trim()}${upper(section)}`;
}

/** Shown in the dialog while a class or section change is typed. */
export function moveNote(name: string, from: string, to: string): string {
  return (
    `${name} moves from ${from} to ${to} as soon as you save. Practice from ${from} they haven't started comes off ` +
    `their list, ${to}'s practice that is still due is added, and ${from} mock papers they haven't started are ` +
    "taken off. Their marks and the work they have done stay with them."
  );
}

/** Shown in the dialog while the name is being corrected. */
export const NAME_NOTE =
  "Report cards and weekly reports already issued keep the name they were issued with. Issue them again to show the corrected name.";

/** Shown in the dialog beside an editable code. */
export const CODE_NOTE =
  "They haven't signed in yet, so their code can still be changed. A new code comes with a new first password, and their old slip stops working.";

/** Shown in place of the code field once someone has signed in. */
export function codeLockedNote(code: string | null): string {
  return `${code ? `${code} is` : "Their code is"} the code they sign in with. It can't be changed now that they have signed in.`;
}

/** Shown in the dialog while a teacher's email or mobile is being changed. */
export function contactNote(name: string): string {
  return (
    `Saving signs ${name} out on every device, because the email and mobile are what they sign in with. ` +
    "Tell them what to sign in with now; their teacher code and their password still work. " +
    "If you import a workbook again, put the new email or mobile on their row there too."
  );
}

/** The page's sentence after a teacher's email or mobile was changed. */
export function contactOutcome(name: string, person: NonNullable<EditResult["person"]>): string {
  const ways = [person.code, person.email, person.mobile].filter((w): w is string => Boolean(w));
  const list = ways.length > 1 ? `${ways.slice(0, -1).join(", ")} or ${ways[ways.length - 1]}` : ways[0] ?? "their teacher code";
  return `Saved. ${name} has been signed out on every device. Tell them to sign in again with ${list}, and the password they already use.`;
}

/** Did this save change a teacher's email or mobile? */
export function contactChanged(result: EditResult): boolean {
  return result.changed.includes("email") || result.changed.includes("mobile");
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The page's sentence after a save that moved a child. */
export function moveOutcome(name: string, moved: NonNullable<EditResult["moved"]>): string {
  const parts: string[] = [];
  if (moved.practiceRemoved) {
    parts.push(`${count(moved.practiceRemoved, "practice set", "practice sets")} from ${moved.from} came off their list`);
  }
  if (moved.practiceAdded) {
    parts.push(`${count(moved.practiceAdded, "practice set", "practice sets")} still due in ${moved.to} ${moved.practiceAdded === 1 ? "was" : "were"} added`);
  }
  if (moved.papersRemoved) {
    parts.push(`${count(moved.papersRemoved, "mock paper", "mock papers")} from ${moved.from} ${moved.papersRemoved === 1 ? "was" : "were"} taken off`);
  }
  const lead = `Saved. ${name} is now in ${moved.to}.`;
  if (!parts.length) return `${lead} They had no unstarted work to move.`;
  const list = parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
  return `${lead} ${list.charAt(0).toUpperCase()}${list.slice(1)}.`;
}

// --- Phase 6 F4: Deactivate, Reactivate and Unlock say what happened ---------

/** The question before a deactivation (#13). */
export function deactivateQuestion(role: EditRole): { eyebrow: string; points: string[] } {
  const points = [
    "They are signed out on every device straight away.",
    "They can't sign in until someone reactivates them.",
  ];
  if (role === "STUDENT") points.push("Their practice, marks and reports are kept.");
  if (role === "TEACHER") points.push("If they teach a class, you are asked about it next.");
  const who = role === "ADMIN" ? "School Admin" : role === "TEACHER" ? "Teacher" : "Student";
  return { eyebrow: `Deactivate ${who}`, points };
}

/** The page's sentence after a deactivation or a reactivation. */
export function statusOutcome(name: string, nowActive: boolean): string {
  return nowActive
    ? `${name} is active again and can sign in with the password they already have.`
    : `${name} is deactivated and has been signed out on every device.`;
}

/** The page's sentence after an Unlock (teacher's, admin's and Super Admin's). */
export function unlockOutcome(name: string): string {
  return `${name} can sign in again. Their password hasn't changed.`;
}
