/**
 * Unassigned Marking (NEW-P4-4, 14 Dec 2026): written work that no teacher
 * can mark now, and every sentence about it, for each sign-in.
 *
 * Under #277 a class's teacher now marks everything set for it this school
 * year, and every teacher keeps read-only sight of what they set. Outside
 * that rule are: a class with no teacher; work set before this school year
 * whose teacher has left the class (a new year's teacher does not see last
 * year's children's answers -- Shailesh, 10 Dec 2026); and practice set for
 * chosen students whose teacher has left. A school admin marks these on
 * Unassigned Marking; a Super Admin sees the list for one school at a time,
 * read-only on screen (Shailesh, 14 Dec 2026). The server decides what is
 * listed (marking_gap_service); this module only words it.
 *
 * Pure, so it is unit-tested (tests/unit/markingWithoutTeacher.test.mjs).
 */

export const MARKING_WITHOUT_TEACHER_HREF = "/admin/marking";
export const MARKING_WITHOUT_TEACHER_TITLE = "Unassigned Marking";

/** The read-only line on an attempt a Super Admin opens. */
export const SUPER_ADMIN_READ_ONLY = "This is the school's work to mark. Its admin marks it on Unassigned Marking.";

export type GapReason = "NO_TEACHER" | "LAST_YEAR" | "TEACHER_LEFT" | "SET_BY_ADMIN";
export type GapKind = "PRACTICE" | "MOCK_PAPER";
export type GapViewer = "ADMIN" | "SUPER_ADMIN";

export interface GapSetBy {
  name: string | null;
  kind: "TEACHER" | "ADMIN" | "STUDENT" | "UNKNOWN";
  active: boolean;
}

export interface GapAttempt {
  attemptId: string;
  student: string | null;
  studentCode: string | null;
  submittedAt: string | null;
  answersToMark: number;
}

export interface GapItem {
  kind: GapKind;
  id: string;
  sectionKey: string | null;
  sectionLabel: string | null;
  title: string | null;
  setOn: string | null;
  setBy: GapSetBy;
  reason: GapReason;
  studentsWaiting: number;
  answersWaiting: number;
  oldestHandIn: string | null;
  attempts: GapAttempt[];
}

export interface GapResponse {
  school: { id: string; name: string };
  canMark: boolean;
  yearStart: string;
  items: GapItem[];
  answersWaiting: number;
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

export const REASON_LABEL: Record<GapReason, string> = {
  NO_TEACHER: "No Teacher Now",
  LAST_YEAR: "Set Last School Year",
  TEACHER_LEFT: "Its Teacher Has Left",
  SET_BY_ADMIN: "Set by an Admin",
};

/** Why nobody but an admin can mark it, and what the reader can do. */
export function reasonSentence(reason: GapReason, viewer: GapViewer): string {
  const admin = viewer === "ADMIN";
  switch (reason) {
    case "NO_TEACHER":
      return admin
        ? "This class has no teacher now. Mark it here, or assign a teacher: they mark this school year's work."
        : "This class has no teacher now. The school's admin marks it here, or assigns a teacher.";
    case "LAST_YEAR":
      return admin
        ? "Set before this school year began. A new year's teacher doesn't see last year's work, so it is marked here."
        : "Set before this school year began. A new year's teacher doesn't see last year's work, so the school's admin marks it.";
    case "TEACHER_LEFT":
      return admin
        ? "Set for chosen students by a teacher who is no longer active, so it is marked here."
        : "Set for chosen students by a teacher who is no longer active, so the school's admin marks it.";
    case "SET_BY_ADMIN":
      return admin
        ? "Set for chosen students by an admin, so an admin marks it."
        : "Set for chosen students by an admin, so the school's admin marks it.";
  }
}

export function kindLabel(kind: GapKind): string {
  return kind === "PRACTICE" ? "Practice" : "Mock Paper";
}

/** Who set it, as the row names them. */
export function setByLabel(setBy: GapSetBy): string {
  if (setBy.kind === "STUDENT") return "The Student (Own Practice)";
  if (!setBy.name) return "Not Recorded";
  return setBy.active ? setBy.name : `${setBy.name} (No Longer Active)`;
}

/** "2 Students · 3 Answers to Mark": a chip, so Title Case. */
export function waitingLine(item: Pick<GapItem, "studentsWaiting" | "answersWaiting">): string {
  return `${plural(item.studentsWaiting, "Student", "Students")} · ${plural(item.answersWaiting, "Answer", "Answers")} to Mark`;
}

export interface GapSection {
  key: string;
  label: string;
  items: GapItem[];
}

/** The items by class, in the server's order; practice for chosen students
 * (no class) last. */
export function bySection(items: GapItem[]): GapSection[] {
  const out: GapSection[] = [];
  const index = new Map<string, GapSection>();
  for (const item of items) {
    const key = item.sectionKey ?? "chosen";
    let group = index.get(key);
    if (!group) {
      group = { key, label: item.sectionKey ? item.sectionLabel || "Class" : "Chosen Students", items: [] };
      index.set(key, group);
      out.push(group);
    }
    group.items.push(item);
  }
  return out.sort((a, b) => Number(a.key === "chosen") - Number(b.key === "chosen"));
}

/** The page's one-line description, for each sign-in. */
export function pageDescription(viewer: GapViewer, schoolName?: string | null): string {
  return viewer === "ADMIN"
    ? "Written answers waiting for a mark that no teacher can give now: a class with no teacher, last school year's work, or practice whose teacher has left. Mark them here."
    : `Written answers at ${schoolName || "this school"} that no teacher can mark now. The school's admin marks them; this view is read-only.`;
}

/** The empty page, for each sign-in. */
export function emptyCopy(viewer: GapViewer, schoolName?: string | null): { title: string; description: string } {
  return viewer === "ADMIN"
    ? {
        title: "Nothing Waiting",
        description: "Every written answer waiting for a mark has a teacher who can mark it.",
      }
    : {
        title: "Nothing Waiting",
        description: `Every written answer at ${schoolName || "this school"} waiting for a mark has a teacher who can mark it.`,
      };
}

/** The School Admin dashboard's next step when anything is waiting; null
 * when nothing is (or the figure couldn't be read). */
export function dashboardStep(answersWaiting: number | null | undefined): { title: string; body: string } | null {
  if (!answersWaiting || answersWaiting <= 0) return null;
  const one = answersWaiting === 1;
  return {
    title: `${plural(answersWaiting, "written answer", "written answers")} ${one ? "has" : "have"} no teacher to mark ${one ? "it" : "them"}`,
    body: "A class with no teacher, last school year's work, or practice whose teacher has left. Mark them on Unassigned Marking, or assign a teacher to a class with none.",
  };
}

/** The line the change dialog adds for a class with last school year's
 * work still waiting for marks (`withoutTeacher`). After the change no new
 * teacher can mark it, so it is marked on Unassigned Marking -- and the
 * dialog never says "Nothing is waiting" while it is. One per class. */
export function lastYearSentences(classes: { label: string; withoutTeacher?: number | null }[]): string[] {
  return classes
    .filter((c) => (c.withoutTeacher ?? 0) > 0)
    .map((c) => {
      const n = c.withoutTeacher as number;
      return `${c.label} also has ${plural(n, "practice set or mock paper", "practice sets or mock papers")} from last school year still waiting for marks. No new teacher can mark ${n === 1 ? "it, so it is" : "them, so they are"} marked on Unassigned Marking.`;
    });
}
