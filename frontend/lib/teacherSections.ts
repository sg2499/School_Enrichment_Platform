/**
 * Deactivating a teacher who still teaches (#273, 2 Dec 2026).
 *
 * The server answers TEACHER_HOLDS_SECTIONS with the classes the teacher
 * holds now and, for each, what is still waiting for marks: practice
 * attempts, and handed-in mock papers with a written answer not yet marked. The People screen shows them and asks before ending them: the
 * classes end with the deactivation, each is left with no teacher until the
 * school admin assigns one, and reactivating the teacher later does not give
 * them back (Shailesh's D3 and D4).
 *
 * Pure, so it is unit-tested (tests/unit/teacherSections.test.mjs).
 */

export const HOLDS_SECTIONS_CODE = "TEACHER_HOLDS_SECTIONS";

export interface HeldSection {
  id: string;
  label: string;
  waitingPractice: number;
  waitingPapers: number;
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

/** The classes from the refusal's details, or null if they are not there
 * in the shape expected. Whatever the server sent is checked, not trusted. */
export function readHeldSections(value: unknown): HeldSection[] | null {
  if (!Array.isArray(value) || value.length === 0) return null;
  const out: HeldSection[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== "object") return null;
    const { id, label, waitingPractice, waitingPapers } = entry as Record<string, unknown>;
    if (typeof id !== "string" || !id || typeof label !== "string" || !label) return null;
    out.push({ id, label, waitingPractice: count(waitingPractice), waitingPapers: count(waitingPapers) });
  }
  return out;
}

function listed(labels: string[]): string {
  if (labels.length <= 1) return labels.join("");
  return `${labels.slice(0, -1).join(", ")} and ${labels[labels.length - 1]}`;
}

export interface EndClassesCopy {
  /** "5A Mathematics and 5B Mathematics will have no teacher until you assign one." */
  lead: string;
  /** "9 practice attempts and 2 mock papers in these classes are still
   * waiting for marks." -- null when nothing is waiting. */
  waiting: string | null;
  /** "Reactivating Anita Rao later won't give them back." */
  reactivation: string;
  /** "End Classes and Deactivate" */
  confirm: string;
}

export function endClassesCopy(name: string, sections: HeldSection[]): EndClassesCopy {
  const many = sections.length !== 1;
  const practice = sections.reduce((sum, s) => sum + s.waitingPractice, 0);
  const papers = sections.reduce((sum, s) => sum + s.waitingPapers, 0);
  const parts = [
    practice > 0 ? `${practice} practice attempt${practice === 1 ? "" : "s"}` : null,
    papers > 0 ? `${papers} mock paper${papers === 1 ? "" : "s"}` : null,
  ].filter((p): p is string => p !== null);
  const one = parts.length === 1 && practice + papers === 1;
  return {
    lead: `${listed(sections.map((s) => s.label))} will have no teacher until you assign one.`,
    // #277: the next teacher assigned to the class marks it.
    waiting: parts.length
      ? `${parts.join(" and ")} in ${many ? "these classes" : "this class"} ${one ? "is" : "are"} still waiting for marks. The next teacher you assign marks ${one ? "it" : "them"}.`
      : null,
    reactivation: `Reactivating ${name} later won't give ${many ? "them" : "it"} back.`,
    confirm: many ? "End Classes and Deactivate" : "End Class and Deactivate",
  };
}
