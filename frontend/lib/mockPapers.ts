/**
 * Mock papers (#166 step 3): the words and small sums the test builder and
 * the paper page share. The rules are on the server (mock_paper_service,
 * paper_formats); these only describe them.
 */
import { answerGiven } from "@/lib/attachments";
import type { FormatSection, PaperFormat, PaperSection, PaperStatus, QuestionKind, SitPlace, SitSection } from "@/types/mockPapers";

/**
 * Whether this reader is offered New Paper for this section (A-049, P4-D11):
 * the section's teacher, when its course has approved questions for papers.
 * Every pattern today is CBSE Class 5 (#266); elsewhere a paper can't be
 * built, and the page says so instead. A server that doesn't send
 * canBuildPapers yet (one deploy ahead of the other) counts as "can", as
 * before.
 */
export function canBuildPapersFor(
  role: string,
  section: Pick<PaperSection, "canChange" | "canBuildPapers"> | null | undefined,
): boolean {
  return role === "TEACHER" && Boolean(section?.canChange) && section?.canBuildPapers !== false;
}

/** A course as the page names it: "Class 5 Mathematics". A course's own
 *  name says only the subject, and a teacher may teach it in two classes. */
export function paperCourseName(section: Pick<PaperSection, "classLevelCode" | "boardCourseName">): string | null {
  if (!section.boardCourseName) return null;
  return section.classLevelCode ? `Class ${section.classLevelCode} ${section.boardCourseName}` : section.boardCourseName;
}

/** What the page says for a section whose course can't have papers yet.
 *  Never about approval: a school doesn't see Krama's review (P4-D10). */
export function papersUnavailable(role: string, courseName: string | null | undefined): { title: string; description: string } {
  const course = courseName || "this subject";
  return {
    title: "Mock Papers Not Available Yet",
    description:
      role === "TEACHER"
        ? `Mock papers aren't available for ${course} yet, so there's no New Paper for this section.`
        : `Mock papers aren't available for ${course} yet, so this section's teacher can't build one.`,
  };
}

/** A student's empty list. A paper is promised only where one can be set,
 *  in the title as much as the sentence; a server that doesn't say
 *  (undefined) gets the words it always had. */
export function noPaperForStudent(papersCanBeSet: boolean | undefined): { title: string; description: string } {
  return papersCanBeSet === false
    ? { title: "No Mock Papers", description: "There are no mock papers for your class." }
    : { title: "No Paper Yet", description: "When your teacher sets a mock paper for your class, it appears here." };
}

export const STATUS_LABEL: Record<PaperStatus, string> = {
  DRAFT: "Draft",
  SCHEDULED: "Approved, Not Open Yet",
  OPEN: "Open",
  CLOSED: "Closed",
  WITHDRAWN: "Withdrawn",
};

export const STATUS_TONE: Record<PaperStatus, "neutral" | "brand" | "success" | "warning" | "danger"> = {
  DRAFT: "warning",
  SCHEDULED: "brand",
  OPEN: "success",
  CLOSED: "neutral",
  WITHDRAWN: "danger",
};

export const KIND_LABEL: Record<QuestionKind, string> = {
  ANY: "Any kind",
  CHOICE: "Multiple choice",
  NUMBER: "Number or short answer",
  WRITTEN: "Long answer in steps",
  CASE_STUDY: "Case study",
};

export const DIFFICULTY_LABEL = { easy: "Easy", medium: "Medium", hard: "Challenging" } as const;

export const MARK_CHOICES = [1, 2, 3, 4, 5] as const;

/** The kinds a question of these marks can be (4 marks is the case study;
 *  long answers in steps are 3 or 5 marks, #208; multiple choice is 1 mark,
 *  because a 2-mark question has its working marked: #214, Ashalatha,
 *  3 Nov 2026). */
export function kindsFor(marks: number): QuestionKind[] {
  if (marks === 4) return ["CASE_STUDY"];
  if (marks === 1) return ["ANY", "CHOICE", "NUMBER"];
  if (marks === 2) return ["ANY", "NUMBER"];
  return ["ANY", "NUMBER", "WRITTEN"];
}

/** A section with its marks changed, its kind kept if it still fits. */
export function withMarks(section: FormatSection, marks: number): FormatSection {
  const kinds = kindsFor(marks);
  return { ...section, marks, kind: kinds.includes(section.kind) ? section.kind : kinds[0] };
}

export function sectionMarks(section: Pick<FormatSection, "marks" | "count">): number {
  return (Number(section.marks) || 0) * (Number(section.count) || 0);
}

export function totalMarks(format: Pick<PaperFormat, "sections">): number {
  return format.sections.reduce((sum, s) => sum + sectionMarks(s), 0);
}

/** "15 questions × 1 mark, 1 either/or" */
export function sectionText(section: Pick<FormatSection, "marks" | "count" | "choices">): string {
  const q = `${section.count} ${section.count === 1 ? "question" : "questions"} × ${section.marks} ${section.marks === 1 ? "mark" : "marks"}`;
  return section.choices > 0 ? `${q}, ${section.choices} with an either/or choice` : q;
}

/** "2 hours", "1 hour 30 minutes", "40 minutes" */
export function durationText(minutes: number): string {
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  const parts = [];
  if (h) parts.push(`${h} ${h === 1 ? "hour" : "hours"}`);
  if (m || !h) parts.push(`${m} ${m === 1 ? "minute" : "minutes"}`);
  return parts.join(" ");
}

export function nextSectionName(sections: Pick<FormatSection, "name">[]): string {
  const used = new Set(sections.map((s) => s.name));
  for (let i = 0; i < 26; i += 1) {
    const name = `Section ${String.fromCharCode(65 + i)}`;
    if (!used.has(name)) return name;
  }
  return `Section ${sections.length + 1}`;
}

export function blankSection(sections: FormatSection[]): FormatSection {
  return { name: nextSectionName(sections), marks: 1, count: 5, choices: 0, kind: "ANY" };
}

/** The value a <input type="datetime-local"> shows for a moment, in the
 *  viewer's own time zone. */
export function toLocalInput(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** What the server is sent for a datetime-local value: the same moment with
 *  its offset, so "9:00 am" means 9:00 am where the teacher is. */
export function fromLocalInput(value: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

/** A paper opens tomorrow at 9 am and closes a week later, unless changed. */
export function defaultWindow(now: Date): { opens: string; closes: string } {
  const opens = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 9, 0);
  const closes = new Date(opens.getTime() + 7 * 24 * 60 * 60 * 1000);
  closes.setHours(18, 0, 0, 0);
  return { opens: toLocalInput(opens), closes: toLocalInput(closes) };
}

/** The format as the server takes it, from what the builder holds (numbers
 *  typed as text become numbers; an empty field stays as given so the
 *  server can say what's missing). */
export function formatForServer(format: PaperFormat): PaperFormat {
  const num = (v: unknown) => (typeof v === "string" && v.trim() !== "" && !Number.isNaN(Number(v)) ? Number(v) : v) as number;
  return {
    ...format,
    sections: format.sections.map((s) => ({ ...s, marks: num(s.marks), count: num(s.count), choices: num(s.choices) })),
    timeMinutes: num(format.timeMinutes),
    readingMinutes: num(format.readingMinutes),
    applicationMin: format.applicationMin === null ? null : num(format.applicationMin),
    difficulty: format.difficulty
      ? { easy: num(format.difficulty.easy), medium: num(format.difficulty.medium), hard: num(format.difficulty.hard) }
      : null,
  };
}

// --- step 4: sitting the paper ------------------------------------------------------------

/** "1:05:09" or "04:59": the time left, never below zero. */
export function countdownText(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

/** The half of a place the student is answering: the chosen one of an
 *  either/or pair (none yet: the first), or the only one. */
export function activeHalf(place: SitPlace) {
  if (!place.choiceGroup) return place.halves[0];
  return place.halves.find((h) => h.slotId === place.chosenSlotId) ?? null;
}

/** A place counts as answered when every part of the half being answered
 *  has something in it. `answers` holds what is typed now, by question, and
 *  `attached` the PDF on each, which is an answer in its own right on a
 *  question a teacher marks (A-041; `attachments.answerGiven` has the rule).
 *  `attached` is optional so a caller that has no files reads as before. */
export function placeAnswered(
  place: SitPlace,
  answers: Record<string, string>,
  attached: Record<string, unknown | null> = {},
): boolean {
  const half = activeHalf(place);
  if (!half) return false;
  return half.parts.every((p) =>
    answerGiven({
      value: answers[p.id],
      // `attached` is what the screen holds now, so a removed file is a key
      // with null in it and must win over the one the paper loaded with. Only
      // a key that is absent falls back (`??` would have read the old file).
      attachment: p.id in attached ? attached[p.id] : p.attachment,
      teacherMarked: p.teacherMarked,
    }),
  );
}

export function answeredCount(
  sections: SitSection[],
  answers: Record<string, string>,
  attached: Record<string, unknown | null> = {},
): { answered: number; total: number } {
  let answered = 0;
  let total = 0;
  for (const s of sections) {
    for (const place of s.places) {
      total += 1;
      if (placeAnswered(place, answers, attached)) answered += 1;
    }
  }
  return { answered, total };
}

/** Whether a place has nothing in it at all -- no part typed and no PDF
 *  (25 Nov 2026).
 *
 *  Not the opposite of `placeAnswered`, and that is the point. `placeAnswered`
 *  asks whether a place is *finished*, so a two-part question with one box
 *  filled is not yet answered, and the progress count is right to say so. But
 *  the warning before Hand In names those same places "Questions not
 *  answered" and says "Questions left blank get no marks" -- and a place with
 *  one part filled is neither blank nor worth no marks. A child was being
 *  told the work they had done did not count.
 *
 *  So: the count of what is finished uses `placeAnswered`, and the warning
 *  about what is blank uses this. Practice already draws the same
 *  distinction, between its progress strip and its Submit confirmation. */
export function placeBlank(
  place: SitPlace,
  answers: Record<string, string>,
  attached: Record<string, unknown | null> = {},
): boolean {
  const half = activeHalf(place);
  if (!half) return true;
  return !half.parts.some((p) =>
    answerGiven({
      value: answers[p.id],
      attachment: p.id in attached ? attached[p.id] : p.attachment,
      teacherMarked: p.teacherMarked,
    }),
  );
}

/** How many places a child is about to hand in with nothing in them. */
export function blankCount(
  sections: readonly { places: readonly SitPlace[] }[],
  answers: Record<string, string>,
  attached: Record<string, unknown | null> = {},
): number {
  let blank = 0;
  for (const s of sections) for (const place of s.places) if (placeBlank(place, answers, attached)) blank += 1;
  return blank;
}

/** How the paper was handed in, in words. */
export function handedInText(how: string | null): string {
  if (how === "TIME") return "Handed in when the time ran out, with the answers you had saved.";
  if (how === "CLOSED") return "Handed in when the paper closed, with the answers you had saved.";
  return "You handed in your paper.";
}

export const RESULT_STATE_LABEL = {
  NOT_STARTED: "Not Started",
  IN_PROGRESS: "Sitting Now",
  TO_MARK: "To Mark",
  MARKED: "Marked",
} as const;

/* --- Saving a mock answer, and when a paper may be handed in (A-002) -----
 *
 * The audit of 22 Nov 2026 found that a mock paper was handed in even when
 * an answer had failed to save: the save swallowed its own error, so the
 * flush before handing in always looked successful. The answer was then
 * marked blank, and a mock cannot be re-sat.
 *
 * The bookkeeping lives here, not in the screen, so it can be tested: the
 * screen only reports what happened to each save and asks whether the paper
 * may go. Everything is deliberately plain data.
 */

export type SitSaveProblem = {
  questionId: string;
  /** The server's own sentence, shown to the child as it was written. */
  message: string;
  /** A session that has ended: signing in again is what helps. */
  sessionEnded: boolean;
  /** A dropped connection or a fault on our side: sending it again helps.
   *  A refusal (too long, say) will be refused again until it is changed. */
  retryable: boolean;
};

export type SitSaves = {
  /** Typed but not yet sent (the debounce), or waiting to be sent again. */
  pending: Set<string>;
  /** The last save for this question failed, whatever the reason. */
  unsaved: Set<string>;
  /** The newest save started per question, so a slow older one cannot
   *  report over a newer one's result. */
  seq: Record<string, number>;
  /** The most recent failure, for the sentence shown when handing in. */
  problem: SitSaveProblem | null;
};

export function newSitSaves(): SitSaves {
  return { pending: new Set(), unsaved: new Set(), seq: {}, problem: null };
}

/** The child typed: this answer is now waiting to be sent. */
export function markTyped(s: SitSaves, questionId: string): void {
  s.pending.add(questionId);
}

/** Runs work for one key strictly after the previous work for that key
 *  (#264).
 *
 *  The mock sitting page fired a second PUT for a question while the first
 *  was still in flight. The SCREEN was already safe -- A-002's tracker makes
 *  an overtaken response say nothing -- but the SERVER is not: if the older
 *  request reaches it last, it overwrites the newer answer in the database
 *  while the screen says saved, and the child loses what they typed without
 *  anything looking wrong. Practice has chained its saves for this reason;
 *  this is the same rule, in a form that can be tested.
 *
 *  A failed save does not block the next one: the chain continues from it,
 *  so one refused request cannot wedge a question for the rest of the paper.
 */
export function chainByKey(
  queue: Record<string, Promise<void>>,
  key: string,
  work: () => Promise<void>,
): Promise<void> {
  const previous = queue[key] ?? Promise.resolve();
  const run = previous.catch(() => {}).then(work);
  queue[key] = run;
  void run.catch(() => {}).finally(() => {
    if (queue[key] === run) delete queue[key];
  });
  return run;
}

/** A save is going out now. Returns its number, to be given back to
 *  `finishSave` so an older save that lands late is ignored. */
export function startSave(s: SitSaves, questionId: string): number {
  s.pending.delete(questionId);
  const n = (s.seq[questionId] ?? 0) + 1;
  s.seq[questionId] = n;
  return n;
}

/** The word to put on a question after one of its saves has just SUCCEEDED
 *  (#264).
 *
 *  Not always "saved". Saves for one question are chained, so this one can
 *  land while newer typing for the same question is still waiting its turn --
 *  the child typed again during the save, or during the debounce before it.
 *  The server holds THIS answer, not that one, so "Saved" would be the very
 *  claim the chaining exists to stop: the screen saying saved while the
 *  database is behind what the child typed.
 *
 *  `pending` is exactly that window. `schedule` puts the question there on
 *  every keystroke and `startSave` takes it out when its request actually
 *  goes, so the word cannot stick on "Saving" -- something is always coming.
 *
 *  (The window itself is not new: it already existed during the debounce
 *  delay. Chaining widens it to the length of the save in front, which is
 *  what made it worth saying out loud.)
 */
export function labelAfterSave(s: SitSaves, questionId: string): "saved" | "saving" {
  return s.pending.has(questionId) ? "saving" : "saved";
}

/** A save came back. A result from anything but the newest save for that
 *  question is thrown away. */
export function finishSave(
  s: SitSaves,
  questionId: string,
  n: number,
  outcome: "saved" | "failed",
  problem?: SitSaveProblem,
): void {
  if (s.seq[questionId] !== n) return; // an older save, landing late
  if (outcome === "saved") {
    s.unsaved.delete(questionId);
    if (s.problem?.questionId === questionId) s.problem = null;
    return;
  }
  s.unsaved.add(questionId);
  if (problem) s.problem = problem;
}

/** The paper was handed in by the server, or reloaded: start afresh. */
export function clearSitSaves(s: SitSaves): void {
  s.pending.clear();
  s.unsaved.clear();
  s.problem = null;
}

/** Everything to send before handing in: what was typed and not yet sent,
 *  AND anything whose last save failed. A refused save is never put back
 *  into `pending`, so without the second half it would never be sent again
 *  and the child could never hand in. */
export function idsToResend(s: SitSaves): string[] {
  return [...new Set([...s.pending, ...s.unsaved])];
}

export type HandInBlock = {
  /** What the child reads. Carries the server's own reason where there is
   *  one, and says what will actually help -- never a bare count. */
  message: string;
  /** A session that has ended: signing in again is the way out. */
  sessionEnded: boolean;
};

/**
 * May this paper be handed in? Called after the flush.
 *
 * `pastDeadline` is the one exception, and it is keyed on the time, not on
 * who pressed: once the deadline has passed the server refuses every save
 * (`TIME_UP`) and hands the paper in itself, so there is nothing left to
 * save and nothing to be gained by refusing. That also lets a child hand in
 * by hand if the automatic hand-in failed while they were offline.
 */
export function handInBlock(
  s: SitSaves,
  { pastDeadline, questionName }: { pastDeadline: boolean; questionName?: (questionId: string) => string },
): HandInBlock | null {
  if (pastDeadline) return null;
  const stuck = idsToResend(s);
  if (stuck.length === 0) return null;
  const name = (id: string) => questionName?.(id) ?? "one of your answers";
  const which = stuck.length === 1 ? `Your answer to ${name(stuck[0])} has not saved yet.` : `${stuck.length} of your answers have not saved yet.`;
  const problem = s.problem && stuck.includes(s.problem.questionId) ? s.problem : null;
  const why = problem ? ` ${problem.message}` : "";
  // What will actually help. Telling a child to press again when the server
  // will refuse the same answer again, or when their session has ended,
  // sends them round in a circle.
  const next = problem?.sessionEnded
    ? "Sign in again on this device, then press Hand In."
    : problem && !problem.retryable
      ? "Change that answer, then press Hand In."
      : "Press Hand In again to try once more.";
  return {
    message: `${which}${why} Nothing has been handed in, and your answers are still on this page. ${next}`,
    sessionEnded: problem?.sessionEnded === true,
  };
}

// --- Phase 6 F4: the page's own sentences, by role and by count ---------------

/** The Mock Papers header, for who is reading it (#12). Only a teacher
 *  builds and approves; an admin oversees; a Super Admin sees no school's
 *  papers from here. */
export function mockPapersHeader(role: "TEACHER" | "ADMIN" | "SUPER_ADMIN"): string {
  if (role === "ADMIN") {
    return "Papers your teachers have made for their sections. Each teacher previews and approves their own; you can open any paper, and delete one when it can't be avoided.";
  }
  if (role === "SUPER_ADMIN") {
    return "Practice papers each school's teachers make for their sections. Each teacher previews and approves their own.";
  }
  return "Practice papers for exams and tests. You preview and approve each paper; students then each get their own version.";
}

/** Under an approved paper's sample copy: how many students have a version. */
export function versionsSentence(versions: number): string {
  if (versions <= 0) return "Below is a sample copy. No student has a version of this paper yet.";
  if (versions === 1) return "Below is a sample copy. This section's 1 student has their own version, with the same kinds of questions and different numbers.";
  return `Below is a sample copy. Each of the ${versions} students has their own version, with the same kinds of questions and different numbers.`;
}

/** After Approve. */
export function approvedNotice(versions: number): string {
  if (versions <= 0) return "Approved. No student in this section has a version yet.";
  if (versions === 1) return "Approved. This section's 1 student has their own version, ready when the paper opens.";
  return `Approved. ${versions} students each have their own version, ready when the paper opens.`;
}

/** A withdrawn paper's one banner (#11). A paper can be withdrawn only
 *  before it opens, and withdrawing removes every student's version, so no
 *  student sees it. The reason is the teacher's own words, kept as typed. */
export function withdrawnNotice(reason: string | null | undefined): string {
  const said = (reason ?? "").trim();
  // The reason goes last, so its own punctuation (or none) ends the banner.
  return said ? `Withdrawn. No student sees this paper. The reason given: ${said}` : "Withdrawn. No student sees this paper.";
}
