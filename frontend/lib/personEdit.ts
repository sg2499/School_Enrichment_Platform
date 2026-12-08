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
}

export interface EditForm {
  fullName: string;
  className: string;
  section: string;
  rollNumber: string;
  code: string;
}

export interface EditBody {
  fullName?: string;
  className?: string;
  section?: string;
  rollNumber?: string;
  code?: string;
}

/** What PATCH /roster/people/{id} answers. */
export interface EditResult {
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
  };
}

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
