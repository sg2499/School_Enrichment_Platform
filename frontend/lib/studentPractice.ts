/**
 * What a student's own practice adds up to (4 Oct 2026, UI revamp Phase B,
 * slice 5: the Student workspace).
 *
 * The Student dashboard and the Daily Practice list read the same request
 * (GET /learning/assignments) and, until this slice, each kept its own copy
 * of the status labels, the sort and "what does pressing this row do" --
 * with a TODO in the dashboard asking for exactly this file. The mastheads
 * those two screens now open on print figures worked out from that list,
 * and a figure worked out twice can disagree with itself, so it is worked
 * out once, here, and tested.
 *
 * Everything here is arithmetic on what the server sent. Nothing claims
 * more than the data does:
 *
 *   - A set counts as Completed when the server says COMPLETED, and only then.
 *   - SKIPPED is neither waiting nor done. Nothing sets it today (it exists
 *     only as a column comment in models/learning.py), and if something
 *     ever does it must not be guessed into either pile.
 *   - A score "so far" is said to be so far: while a teacher still has
 *     written answers to mark (reviewStatus PENDING_REVIEW) the score is
 *     not the whole of it yet (learning_service: final = auto + teacher's
 *     marks). Nothing here calls a score "final", or says it can only go
 *     up: a teacher may change a mark they have given, at any time
 *     (learning_service.apply_manual_grades).
 *   - A set still waiting for marks has no percentage worth averaging: it
 *     is left out of the average until it is marked.
 *   - A written answer a teacher gave part marks to is neither right nor
 *     wrong. The server stores is_correct as "full marks or not" for it, so
 *     read naively it shows as Incorrect; answerState() reads the marks.
 *
 * Its only runtime import is another listed unit (lib/attachments), so it is
 * unit-tested directly (scripts/run-unit-tests.mjs).
 */
import { answerGiven } from "@/lib/attachments";
import { floorPercent, wholePercent } from "@/lib/percentages";
import type { AttemptAnswerResult, AttemptResult, StudentAssignmentSummary } from "@/types/learning";

type AssignmentStatus = StudentAssignmentSummary["status"];

/** The name of this screen, everywhere it is named: the rail, the tab, the
 *  way back from a set, a sentence that points at it. It was "Today's
 *  Practice" in some of those and "Daily Practice" in others. */
export const PRACTICE_LIST_NAME = "Daily Practice";
export const PRACTICE_LIST_HREF = "/student/practice";

export const STATUS_LABEL: Record<AssignmentStatus, string> = {
  PENDING: "Not Started",
  IN_PROGRESS: "In Progress",
  COMPLETED: "Completed",
  SKIPPED: "Skipped",
};

/** What is waiting comes before what is behind: in progress, then not
 *  started, then done. */
export const STATUS_ORDER: Record<AssignmentStatus, number> = {
  IN_PROGRESS: 0,
  PENDING: 1,
  COMPLETED: 2,
  SKIPPED: 3,
};

export type PracticeActionLabel = "Start" | "Continue" | "View Result";

/**
 * The address of one attempt's stored result. Opening it only shows the
 * result; the attempt page without these parameters starts (or carries on)
 * an attempt, so a result must always be shown at this address -- the list's
 * View Result, and the page itself straight after Submit (#201).
 */
export function resultHref(assignmentTargetId: string, attemptId: string): string {
  return `${PRACTICE_LIST_HREF}/${assignmentTargetId}?attemptId=${attemptId}&view=result`;
}

/** What opening a set does, and where it goes. */
export function practiceAction(item: StudentAssignmentSummary): { label: PracticeActionLabel; href: string } {
  const base = `${PRACTICE_LIST_HREF}/${item.assignmentTargetId}`;
  if (item.status === "COMPLETED" && item.latestAttempt) {
    // Straight to the stored result. The attempt page must not start an
    // attempt for this, or looking at a result would use up a re-attempt.
    return { label: "View Result", href: resultHref(item.assignmentTargetId, item.latestAttempt.id) };
  }
  if (item.status === "IN_PROGRESS") return { label: "Continue", href: base };
  return { label: "Start", href: base };
}

/**
 * A set the teacher gave this student another try at, not yet started
 * (Phase 6 rehearsal, issue 2). The set stays Completed, so its row opens
 * the result as before; the try is offered beside it. A grant is only
 * possible once every attempt is used (routes_practice_tracker), so extra
 * attempts on the target with one still free means a granted try is
 * waiting. Starting it moves the set back to In Progress, and the row says
 * Continue; the latest attempt must also be handed in, so an open one is
 * never offered twice.
 */
export function grantedTryLeft(item: StudentAssignmentSummary): boolean {
  const latest = item.latestAttempt;
  return (
    item.status === "COMPLETED" &&
    item.bonusAttempts > 0 &&
    !!latest &&
    latest.status !== "IN_PROGRESS" &&
    latest.attemptNumber < item.maxAttempts + item.bonusAttempts
  );
}

/** Where Try Again goes: the set's own page with nothing after it, which
 *  starts the next attempt, as the result page's own Try Again does. */
export function tryAgainHref(item: StudentAssignmentSummary): string {
  return `${PRACTICE_LIST_HREF}/${item.assignmentTargetId}`;
}

export interface PracticeSummary {
  /** In progress first, then not started: the list's own order. */
  waiting: StudentAssignmentSummary[];
  inProgress: number;
  notStarted: number;
  /** Most recently marked first. */
  completed: StudentAssignmentSummary[];
  skipped: StudentAssignmentSummary[];
  /** Completed sets with a granted try still to take (grantedTryLeft); they
   *  are counted under completed, as before. */
  extraTries: StudentAssignmentSummary[];
  /** Everything except SKIPPED. */
  countable: number;
}

export function summarisePractice(assignments: readonly StudentAssignmentSummary[]): PracticeSummary {
  const sorted = [...assignments].sort((a, b) => STATUS_ORDER[a.status] - STATUS_ORDER[b.status]);
  const waiting = sorted.filter((a) => a.status === "IN_PROGRESS" || a.status === "PENDING");
  const completed = sorted
    .filter((a) => a.status === "COMPLETED")
    .sort((a, b) =>
      (b.latestAttempt?.evaluation?.evaluatedAt ?? "").localeCompare(a.latestAttempt?.evaluation?.evaluatedAt ?? ""),
    );
  return {
    waiting,
    inProgress: waiting.filter((a) => a.status === "IN_PROGRESS").length,
    notStarted: waiting.filter((a) => a.status === "PENDING").length,
    completed,
    skipped: sorted.filter((a) => a.status === "SKIPPED"),
    extraTries: completed.filter(grantedTryLeft),
    countable: waiting.length + completed.length,
  };
}

export interface LatestScore {
  finalScore: number;
  maxScore: number;
  /** The set it is the score of. */
  title: string;
  /** A teacher still has written answers of this set to mark. */
  stillBeingMarked: boolean;
}

/** The most recently marked set's score, or null when nothing is marked. */
export function latestScore(summary: PracticeSummary): LatestScore | null {
  for (const item of summary.completed) {
    const evaluation = item.latestAttempt?.evaluation;
    if (!evaluation) continue;
    return {
      finalScore: evaluation.finalScore,
      maxScore: evaluation.maxScore,
      title: item.learningActivity.title,
      stillBeingMarked: stillBeingMarked(item),
    };
  }
  return null;
}

/** A teacher still has written answers of this set to mark. */
export function stillBeingMarked(item: StudentAssignmentSummary): boolean {
  return item.latestAttempt?.evaluation?.reviewStatus === "PENDING_REVIEW";
}

/**
 * The mean of each marked set's own percentage, as a whole number, with how
 * many sets it is the mean of -- or null when no set has a score to take a
 * percentage of. Each set counts once, however many questions it has.
 *
 * A set whose written answers are still waiting for a teacher is not a
 * marked set: its score so far leaves those marks out, and averaging it in
 * would pull the figure down for work nobody has judged yet. It joins the
 * average when it is marked.
 */
export function averageScore(summary: PracticeSummary): { percent: number; sets: number } | null {
  const percents: number[] = [];
  for (const item of summary.completed) {
    const evaluation = item.latestAttempt?.evaluation;
    if (!evaluation || !(evaluation.maxScore > 0) || stillBeingMarked(item)) continue;
    percents.push((evaluation.finalScore / evaluation.maxScore) * 100);
  }
  if (percents.length === 0) return null;
  const mean = percents.reduce((sum, value) => sum + value, 0) / percents.length;
  return { percent: floorPercent(mean) ?? 0, sets: percents.length };
}

/* One rule for every percentage a child or parent sees: round DOWN, so 6 of 9
 * is 66% here, on My Progress and on the Weekly Report alike (12 Nov 2026:
 * Daily Practice rounded to 67% while the Weekly Report floored to 66%).
 *
 * 24 Nov 2026 (A-010): that rule, which this module used to keep its own copy
 * of, now lives in lib/percentages.ts and is shared with the server, My
 * Progress, Class Analytics, the overview screens and the Super Admin
 * figures. Nothing outside this module used the copy. */

/** "set" or "sets". */
export function setWord(count: number): string {
  return count === 1 ? "set" : "sets";
}

/** The one thing worth doing next. The same shape MastheadNextStep draws
 *  (components/ui/MastheadNextStep.tsx), kept structural so this file has
 *  no component import. */
export interface StudentNextStep {
  title: string;
  body: string;
  action?: { href: string; label: string };
}

export type PracticeLoad = { kind: "loading" } | { kind: "error" } | { kind: "ready"; summary: PracticeSummary };

/**
 * What the dashboard's masthead tells a student to do next. null while the
 * list is still loading (the strip then draws its own placeholder).
 *
 * Every sentence is about this student's own list:
 *   - it could not be read: say so, and never fall back to "nothing to do",
 *     which would be a guess;
 *   - nothing has been assigned: say that, and what will happen when it is;
 *   - something is open or waiting: name it, and go straight to it;
 *   - everything is done: say so, with the results one click away.
 */
export function studentNextStep(load: PracticeLoad): StudentNextStep | null {
  if (load.kind === "loading") return null;

  if (load.kind === "error") {
    return {
      title: "We couldn't check your practice",
      body: `Nothing you've done is lost. Try again below, or open ${PRACTICE_LIST_NAME} directly.`,
      action: { href: PRACTICE_LIST_HREF, label: `Open ${PRACTICE_LIST_NAME}` },
    };
  }

  const { summary } = load;

  if (summary.countable === 0) {
    return {
      title: "No practice assigned yet",
      body: "When your teacher assigns your first practice set, it will appear right here.",
    };
  }

  const next = summary.waiting[0];

  // A set already open comes first; a try the teacher gave comes next, before
  // anything not started and before "all caught up" (Phase 6 rehearsal,
  // issue 2: the dashboard didn't mention it at all).
  const granted = summary.extraTries[0];
  if (granted && next?.status !== "IN_PROGRESS") {
    const others = summary.extraTries.length - 1;
    const waitingCount = summary.waiting.length;
    return {
      title: "Your teacher gave you another try",
      body: `You can have another go at ${granted.learningActivity.title}.${
        others > 0 ? ` ${others} more ${setWord(others)} ${others === 1 ? "has" : "have"} another try too.` : ""
      }${waitingCount > 0 ? ` ${waitingCount} more ${waitingCount === 1 ? "is" : "are"} waiting after that.` : ""}`,
      action: { href: tryAgainHref(granted), label: "Try Again" },
    };
  }

  if (!next) {
    const done = summary.completed.length;
    return {
      title: "You're all caught up",
      body: `${done === 1 ? "The practice set" : `All ${done} practice sets`} your teacher has assigned ${done === 1 ? "is" : "are"} done. The next one will show up here when your teacher assigns it.`,
      action: { href: PRACTICE_LIST_HREF, label: "See Your Results" },
    };
  }

  const waiting = summary.waiting.length;
  const action = practiceAction(next);
  const minutes = next.learningActivity.estimatedMinutes;
  const more = waiting - 1;
  const after = more > 0 ? ` ${more} more ${more === 1 ? "is" : "are"} waiting after that.` : "";

  if (next.status === "IN_PROGRESS") {
    return {
      title: "Pick up where you left off",
      body: `You started ${next.learningActivity.title}. It's still open, so carry on whenever you're ready.${after}`,
      action: { href: action.href, label: "Continue Practice" },
    };
  }

  return {
    title: waiting === 1 ? "One practice set is ready for you" : `${waiting} practice sets are ready for you`,
    body: `Next up: ${next.learningActivity.title}${minutes ? `, about ${minutes} minutes` : ""}.${after}`,
    action: { href: action.href, label: "Start Practice" },
  };
}

/** How one answer was marked. */
export type AnswerState = "correct" | "partial" | "incorrect" | "pending";

/**
 * A teacher's marks, when there are any, are the answer: full marks is
 * correct, none is incorrect, anything between is part marks. Otherwise it
 * is what automatic marking said, and an answer nothing has marked yet is
 * pending. Automatic marking can give part marks too (Phase 4, #164: a
 * right number with a required unit missing loses only the unit mark), and
 * the server stores is_correct false for it, so the marks are read here
 * as well: some but not all is part marks, not Incorrect.
 */
export function answerState(
  answer: Pick<AttemptAnswerResult, "isCorrect" | "manualScore" | "maxScore"> & Partial<Pick<AttemptAnswerResult, "autoScore">>,
): AnswerState {
  const manual = answer.manualScore;
  if (typeof manual === "number") {
    if (manual >= answer.maxScore) return "correct";
    if (manual <= 0) return "incorrect";
    return "partial";
  }
  if (answer.isCorrect === true) return "correct";
  const auto = answer.autoScore;
  if (answer.isCorrect === false && typeof auto === "number" && auto > 0 && auto < answer.maxScore) return "partial";
  if (answer.isCorrect === false) return "incorrect";
  return "pending";
}

/**
 * The answer key as a student reads it: with its unit when the unit counts
 * ("250 grams"), and as it is when the key already says one or none is
 * sent.
 */
export function correctAnswerText(
  answer: Pick<AttemptAnswerResult, "correctAnswer"> & Partial<Pick<AttemptAnswerResult, "answerUnitLabel" | "questionType">>,
): string | null {
  const key = answer.correctAnswer;
  if (key === null || key === undefined) return null;
  if (key.includes(";") && hasParts(answer.questionType)) return partsText(key);
  const unit = answer.answerUnitLabel;
  if (!unit || !/^\s*[-+]?[\d,]*\.?\d+\s*$/.test(key)) return key;
  return `${key.trim()} ${unit}`;
}

/**
 * An answer in parts as a person reads it (#160): "21310;22410" is shown
 * "21310; 22410", and a box left empty as "—". Anything else as it is.
 */
/** Question types whose answer can come in parts joined by ";". */
export function hasParts(questionType: string | null | undefined): boolean {
  return ["numeric entry", "text entry"].includes((questionType ?? "").trim().toLowerCase());
}

export function partsText(text: string | null | undefined, questionType?: string | null): string {
  if (!text) return "";
  // A written answer keeps its own semicolons and line breaks (review).
  if (!text.includes(";") || (questionType !== undefined && !hasParts(questionType))) return text;
  return text
    .split(";")
    .map((part) => part.trim() || "—")
    .join("; ");
}

/** The boxes of an answer in parts, from what is saved ("94;" -> ["94", ""]). */
export function splitParts(value: string, count: number): string[] {
  const parts = value === "" ? [] : value.split(";");
  return Array.from({ length: count }, (_, i) => parts[i] ?? "");
}

/** What is saved from the boxes: joined with ";" (a ";" typed in a box is
 *  dropped, as it would split the box), or "" when all are empty. Not
 *  trimmed: this runs on every keystroke, and "1 1/2" must survive its
 *  space; marking ignores the spaces around each part. */
export function joinParts(parts: string[]): string {
  return parts.every((part) => part.trim() === "") ? "" : parts.map((part) => part.replace(/;/g, "")).join(";");
}

/** The longest answer the server keeps, in practice and on a mock paper
 *  (learning_service.ANSWER_MAX_CHARS). The answer boxes stop there. */
export const ANSWER_MAX = 2000;

/** One box's share of it in an answer of `count` parts, so the parts joined
 *  with ";" always fit. */
export function longestPart(count: number): number {
  return Math.floor((ANSWER_MAX - (count - 1)) / count);
}

/** Whether every box of an answer in parts has something in it. */
export function partsComplete(value: string, count: number): boolean {
  return splitParts(value, count).every((part) => part.trim() !== "");
}

/** One question as the confirmation before Submit Practice reads it. */
export interface PracticeAnswerSoFar {
  value?: string | null;
  attachment?: unknown | null;
  teacherMarked?: boolean;
}

/**
 * How many questions a child is about to hand in with nothing in them, and
 * how many there are (A-041). An attached PDF is an answer on a question a
 * teacher marks; `attachments.answerGiven` holds that rule, so this screen
 * and the mock paper's hand-in say the same thing.
 */
export function practiceAnsweredCount(answers: readonly PracticeAnswerSoFar[]): { answered: number; blank: number; total: number } {
  const answered = answers.filter((answer) => answerGiven(answer)).length;
  return { answered, blank: answers.length - answered, total: answers.length };
}

/** One question as the progress strip at the top of the set reads it. */
export interface PracticeStripQuestion {
  id: string;
  questionType?: string | null;
  answerBlanks?: number | null;
  teacherMarked?: boolean;
}

/**
 * How many questions the strip at the top of a practice set counts as
 * answered (A-013, 24 Nov 2026).
 *
 * Two rules, and both matter to a child watching the bar fill:
 *   * An answer in parts counts once every box is filled (#160 review), so a
 *     half-filled two-box answer is not yet answered.
 *   * A PDF with nothing typed IS an answer on a question a teacher marks --
 *     the same rule the Submit confirmation uses (lib/attachments.answerGiven).
 *     Before this, the strip knew only about typed text, so a child who
 *     attached their working saw the strip say "1 of 20 answered" while the
 *     confirmation said "2 of 20", and the strip was the one that was wrong:
 *     the server sends that answer to the teacher, it does not score it 0.
 *
 * The strip and the confirmation still differ on a part-filled answer, which
 * is a separate open question about which rule is right, not this fix.
 */
export function practiceStripAnswered(
  questions: readonly PracticeStripQuestion[],
  answers: Readonly<Record<string, string | undefined>>,
  attachments: Readonly<Record<string, unknown | null>>,
): number {
  return questions.filter((q) => {
    const value = answers[q.id];
    const count = q.answerBlanks ?? 1;
    const typedCounts =
      !!value &&
      value.trim().length > 0 &&
      (count > 1 && hasParts(q.questionType) ? partsComplete(value, count) : true);
    if (typedCounts) return true;
    // The attachment rule is asked whatever is or is not typed, never only
    // when the box looks empty: a part-filled answer saved as ";" is not
    // blank to trim() but is blank to the child, and a PDF beside it is
    // still an answer. Passing "" leaves answerGiven judging the PDF alone,
    // which is the one question left once the typed rule has said no.
    return answerGiven({ value: "", attachment: attachments[q.id], teacherMarked: q.teacherMarked });
  }).length;
}

/** The sentence in the confirmation, and never a scolding one: a child may
 *  mean to leave a question out, and this only makes sure they meant to. */
export function blankWarning(blank: number): string | null {
  if (blank <= 0) return null;
  return blank === 1
    ? "1 question has nothing in it. A question left blank gets no marks."
    : `${blank} questions have nothing in them. A question left blank gets no marks.`;
}

/**
 * Where a set's part marks came from, for the figure under "Part Marks":
 * a teacher's marking, or automatic marking of a measured answer whose
 * unit was missing (the reason is then on the answer itself).
 */
export function partMarksHint(
  answers: readonly (Pick<AttemptAnswerResult, "isCorrect" | "manualScore" | "maxScore"> & Partial<Pick<AttemptAnswerResult, "autoScore">>)[],
): string {
  const partial = answers.filter((answer) => answerState(answer) === "partial");
  if (partial.length === 0) return "None";
  const byTeacher = partial.filter((answer) => typeof answer.manualScore === "number").length;
  if (byTeacher === partial.length) return "From your teacher";
  if (byTeacher === 0) return "The reason is below";
  return "Some from your teacher";
}

/**
 * Whether the result can show this answer's correct answer (A-043). The
 * model answer is held back for a question the child can still answer --
 * otherwise leaving it blank would be the way to read the key and re-attempt
 * -- so the result must not draw an empty "Correct Answer" box, and the
 * summary must not promise one that is not there.
 */
export function keyShown(answer: Pick<AttemptAnswerResult, "correctAnswer">): boolean {
  return answer.correctAnswer !== null && answer.correctAnswer !== undefined;
}

/** The hint under "Incorrect": what the child will actually find below. */
export function incorrectHint(answers: readonly AttemptAnswerResult[]): string {
  const wrong = answers.filter((answer) => {
    const state = answerState(answer);
    return state === "incorrect" || state === "partial";
  });
  if (wrong.length === 0) return "None";
  const shown = wrong.filter((answer) => keyShown(answer)).length;
  if (shown === 0) return "Shown when your attempts are used up";
  if (shown < wrong.length) return "Some correct answers are below";
  return shown === 1 ? "The correct answer is below" : "The correct answers are below";
}

/** The marks an answer earned, or null while nothing has marked it. */
export function answerMarks(answer: Pick<AttemptAnswerResult, "autoScore" | "manualScore">): number | null {
  if (typeof answer.manualScore === "number") return answer.manualScore;
  if (typeof answer.autoScore === "number") return answer.autoScore;
  return null;
}

export interface ResultTally {
  correct: number;
  partial: number;
  incorrect: number;
  pending: number;
}

export function resultTally(
  answers: readonly (Pick<AttemptAnswerResult, "isCorrect" | "manualScore" | "maxScore"> & Partial<Pick<AttemptAnswerResult, "autoScore">>)[],
): ResultTally {
  const tally: ResultTally = { correct: 0, partial: 0, incorrect: 0, pending: 0 };
  for (const answer of answers) tally[answerState(answer)] += 1;
  return tally;
}

/** One of a question's options, as a result shows it. */
export interface ResultOption {
  letter: string;
  text: string;
  /** The student picked it. */
  chosen: boolean;
  /** It is (one of) the right answer(s). Always false while `reveal` is
   *  off, so a caller cannot show the key by accident. */
  correct: boolean;
}

/**
 * How a result shows one answer.
 *
 *   - "options": a Single or Multi Select question. The server stores the
 *     answer and the key as letters ("B", "A,C"); read alone, "Your answer
 *     A, correct answer C" under "Which is the greatest?" tells a student
 *     nothing. The options are listed with what was picked and what was
 *     right marked on them.
 *   - "sequence": an Ordering question whose answer is a run of option
 *     letters ("C;A;B"), turned back into the things that were ordered.
 *   - "text": everything else (a number, a word, a written answer), and
 *     anything above that cannot be read with certainty -- shown exactly as
 *     it is stored rather than guessed at.
 */
export type AnswerPresentation =
  | { kind: "options"; options: ResultOption[]; answered: boolean }
  | { kind: "sequence"; yours: string[] | null; right: string[] | null }
  | { kind: "text" };

type PresentableAnswer = Pick<AttemptAnswerResult, "questionType" | "options" | "responseText" | "correctAnswer">;

function optionList(answer: PresentableAnswer): { letter: string; text: string }[] {
  const options = answer.options;
  if (!options) return [];
  return Object.keys(options)
    .sort()
    .map((letter) => ({ letter, text: options[letter] ?? "" }))
    .filter((option) => option.text.trim() !== "");
}

function letters(value: string | null | undefined, separator: string): string[] {
  return (value ?? "")
    .split(separator)
    .map((part) => part.trim().toUpperCase())
    .filter(Boolean);
}

/**
 * `reveal` is whether the right answer may be shown: the result screen
 * shows it for an answer that has been marked, never for one still waiting.
 */
export function answerPresentation(answer: PresentableAnswer, reveal: boolean): AnswerPresentation {
  const type = (answer.questionType ?? "").trim().toLowerCase();
  const options = optionList(answer);
  if (options.length === 0) return { kind: "text" };
  const known = new Set(options.map((option) => option.letter));

  if (type === "single select" || type === "multi select") {
    const chosen = letters(answer.responseText, ",");
    const right = letters(answer.correctAnswer, ",");
    // A stored answer or key that names something that is not one of the
    // options cannot be drawn on the options. Show it as stored.
    if (![...chosen, ...right].every((letter) => known.has(letter))) return { kind: "text" };
    return {
      kind: "options",
      answered: chosen.length > 0,
      options: options.map((option) => ({
        ...option,
        chosen: chosen.includes(option.letter),
        correct: reveal && right.includes(option.letter),
      })),
    };
  }

  if (type === "ordering") {
    const byLetter = new Map(options.map((option) => [option.letter, option.text]));
    const sequence = (value: string | null | undefined): string[] | null => {
      const run = letters(value, ";");
      if (run.length === 0 || !run.every((letter) => known.has(letter))) return null;
      return run.map((letter) => byLetter.get(letter) ?? letter);
    };
    const yours = sequence(answer.responseText);
    const right = reveal ? sequence(answer.correctAnswer) : null;
    // The key is written as the values themselves for some questions
    // ("12;15;20"). Unless both sides read as option letters, show both as
    // stored: one side as text and the other as letters would not compare.
    const answered = (answer.responseText ?? "").trim() !== "";
    if ((answered && !yours) || (reveal && !right)) return { kind: "text" };
    return { kind: "sequence", yours, right };
  }

  return { kind: "text" };
}

/** Attempts still to be had on this set. `attemptsUsed` counts the attempt
 *  the result is for (GET .../result); the ceiling is the one start_attempt
 *  enforces, the assignment's own plus any a teacher has granted. */
export function attemptsLeft(result: Pick<AttemptResult, "maxAttempts" | "bonusAttempts" | "attemptsUsed">): number {
  return Math.max(0, result.maxAttempts + result.bonusAttempts - result.attemptsUsed);
}

/** A score as a whole percentage, or null when there is nothing to take a
 *  percentage of. */
export function scorePercent(finalScore: number, maxScore: number): number | null {
  if (!(maxScore > 0)) return null;
  // part and whole, not a percentage worked out first: (57 / 100) * 100 is
  // 56.999... and used to need an epsilon to floor the right way (A-010).
  return wholePercent(finalScore, maxScore);
}

/**
 * The sentence under a result's title. What it says depends on who has
 * marked what:
 *   - a teacher still has written answers to mark: the score is so far;
 *   - a teacher has marked them: each answer shows what it earned;
 *   - everything was marked automatically: full marks, or where to look.
 *
 * Never "final", and never "it can only go up": a teacher can change a mark
 * they have given (see the note at the top of this file).
 */
export function resultSentence(
  result: Pick<AttemptResult, "reviewStatus" | "finalScore" | "maxScore"> &
    Partial<Pick<AttemptResult, "maxAttempts" | "bonusAttempts" | "attemptsUsed">> & {
      answers?: readonly (Pick<AttemptAnswerResult, "autoScore" | "isCorrect" | "maxScore"> &
        Partial<Pick<AttemptAnswerResult, "manualScore" | "correctAnswer">>)[];
    },
): string {
  if (result.reviewStatus === "PENDING_REVIEW") {
    return "Your written answers are waiting for your teacher's marks, so this is your score so far.";
  }
  const full = result.maxScore > 0 && result.finalScore === result.maxScore;
  if (full) return "Full marks. Every answer right.";
  if (result.reviewStatus === "FINALISED") {
    // #163: a teacher may also have reviewed an automatic mark (part or
    // method marks) on a set with no written answers at all. Without the
    // answers to tell, the written-answer wording stays, as before.
    const written = result.answers ? result.answers.some((a) => a.autoScore === null) : true;
    return written
      ? "Your teacher has marked your written answers. Each answer below shows what it earned."
      : "Your teacher has checked your marks. Each answer below shows what it earned.";
  }
  // Phase 6 rehearsal, issue 1: with attempts left, a blank answer's key is
  // held back (A-043), and each such answer says so. The sentence above them
  // must not promise what they don't show. "Held back" is keyShown's own
  // test, the one the answers and the Incorrect hint use; and a key is only
  // promised for later while there is a later.
  const missed = (result.answers ?? []).filter((answer) => answerState(answer) !== "correct");
  // Only a key the server sent as null is held back; a caller that left the
  // field out says nothing about it.
  const held = missed.filter((answer) => answer.correctAnswer !== undefined && !keyShown({ correctAnswer: answer.correctAnswer })).length;
  const left =
    result.maxAttempts !== undefined && result.bonusAttempts !== undefined && result.attemptsUsed !== undefined
      ? attemptsLeft({ maxAttempts: result.maxAttempts, bonusAttempts: result.bonusAttempts, attemptsUsed: result.attemptsUsed })
      : 0;
  if (held > 0) {
    if (left === 0) return "Look through what you missed below.";
    return held === missed.length
      ? "Look through what you missed below. The correct answers show once your attempts are used up."
      : "Look through what you missed below. Some correct answers show once your attempts are used up.";
  }
  return "Look through what you missed below. Each one shows the correct answer.";
}
