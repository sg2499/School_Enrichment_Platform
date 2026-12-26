/**
 * lib/studentPractice.ts -- what a student's own practice adds up to: the
 * figures in the Student mastheads, the one next step the dashboard names,
 * and how a marked answer is read. The rules that matter: nothing is
 * counted twice or guessed, a score still being marked is said to be so
 * far, and a written answer with part marks is not called wrong.
 *
 * Run with `npm test` (scripts/run-unit-tests.mjs).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  blankWarning,
  incorrectHint,
  ANSWER_MAX,
  joinParts,
  longestPart,
  keyShown,
  partsComplete,
  practiceAnsweredCount,
  partsText,
  splitParts,
  PRACTICE_LIST_HREF,
  PRACTICE_LIST_NAME,
  STATUS_LABEL,
  answerMarks,
  answerPresentation,
  answerState,
  attemptsLeft,
  averageScore,
  correctAnswerText,
  grantedTryLeft,
  latestScore,
  partMarksHint,
  practiceAction,
  resultHref,
  resultSentence,
  resultTally,
  scorePercent,
  setWord,
  stillBeingMarked,
  studentNextStep,
  summarisePractice,
  tryAgainHref,
} from "../../.test-build/lib/studentPractice.mjs";

let n = 0;
function set(status, extra = {}) {
  n += 1;
  return {
    assignmentTargetId: `t${n}`,
    assignmentId: `a${n}`,
    status,
    learningActivity: { title: extra.title ?? `Set ${n}`, estimatedMinutes: extra.minutes ?? null, activityType: "CORE_PRACTICE" },
    dueDate: null,
    reason: "TEACHER_SELECTED",
    maxAttempts: 3,
    bonusAttempts: 0,
    latestAttempt: extra.latestAttempt ?? null,
  };
}
function done(finalScore, maxScore, evaluatedAt, extra = {}) {
  return set("COMPLETED", {
    ...extra,
    latestAttempt: {
      id: `att-${evaluatedAt}`,
      attemptNumber: 1,
      status: "EVALUATED",
      evaluation: { attemptId: "x", autoScore: finalScore, maxScore, finalScore, reviewStatus: extra.reviewStatus ?? "AUTO_FINALISED", evaluatedAt },
    },
  });
}

describe("summarisePractice", () => {
  test("waiting is in progress first, then not started; done is newest first", () => {
    const list = [set("PENDING", { title: "P1" }), done(1, 3, "2026-09-01T10:00:00Z", { title: "Old" }), set("IN_PROGRESS", { title: "I1" }), done(3, 3, "2026-09-20T10:00:00Z", { title: "New" })];
    const s = summarisePractice(list);
    assert.deepEqual(s.waiting.map((a) => a.learningActivity.title), ["I1", "P1"]);
    assert.deepEqual(s.completed.map((a) => a.learningActivity.title), ["New", "Old"]);
    assert.equal(s.inProgress, 1);
    assert.equal(s.notStarted, 1);
    assert.equal(s.countable, 4);
  });

  test("a skipped set is neither waiting nor done, and is not counted", () => {
    const s = summarisePractice([set("SKIPPED"), set("PENDING")]);
    assert.equal(s.skipped.length, 1);
    assert.equal(s.waiting.length, 1);
    assert.equal(s.completed.length, 0);
    assert.equal(s.countable, 1);
  });

  test("the list it was given is not reordered", () => {
    const list = [done(1, 2, "2026-09-01T10:00:00Z"), set("PENDING")];
    const before = list.map((a) => a.assignmentTargetId);
    summarisePractice(list);
    assert.deepEqual(list.map((a) => a.assignmentTargetId), before);
  });

  test("nothing at all is all zeros", () => {
    const s = summarisePractice([]);
    assert.deepEqual([s.waiting.length, s.completed.length, s.skipped.length, s.inProgress, s.notStarted, s.countable], [0, 0, 0, 0, 0, 0]);
  });
});

describe("practiceAction", () => {
  test("a finished set opens its stored result, never a new attempt", () => {
    const item = done(2, 3, "2026-09-20T10:00:00Z");
    const action = practiceAction(item);
    assert.equal(action.label, "View Result");
    assert.equal(action.href, `${PRACTICE_LIST_HREF}/${item.assignmentTargetId}?attemptId=${item.latestAttempt.id}&view=result`);
  });

  test("an open set continues, a new one starts, both on the plain address", () => {
    const open = set("IN_PROGRESS");
    const fresh = set("PENDING");
    assert.deepEqual(practiceAction(open), { label: "Continue", href: `${PRACTICE_LIST_HREF}/${open.assignmentTargetId}` });
    assert.deepEqual(practiceAction(fresh), { label: "Start", href: `${PRACTICE_LIST_HREF}/${fresh.assignmentTargetId}` });
  });

  test("a set marked finished with no attempt on record does not point at a result that is not there", () => {
    const odd = set("COMPLETED");
    assert.equal(practiceAction(odd).label, "Start");
  });
});

describe("resultHref (#201)", () => {
  test("is the address that only shows a result, the same one View Result uses", () => {
    const item = done(1, 3, "2026-10-23T13:20:00Z");
    assert.equal(resultHref(item.assignmentTargetId, item.latestAttempt.id), practiceAction(item).href);
    assert.equal(resultHref("t-1", "a-1"), `${PRACTICE_LIST_HREF}/t-1?attemptId=a-1&view=result`);
  });
});

describe("latestScore and averageScore", () => {
  test("the latest score is the most recently marked set's", () => {
    const s = summarisePractice([done(1, 4, "2026-09-01T10:00:00Z", { title: "Old" }), done(2, 3, "2026-09-20T10:00:00Z", { title: "New" })]);
    assert.deepEqual(latestScore(s), { finalScore: 2, maxScore: 3, title: "New", stillBeingMarked: false });
  });

  test("a set a teacher is still marking says so", () => {
    const s = summarisePractice([done(2, 5, "2026-09-20T10:00:00Z", { reviewStatus: "PENDING_REVIEW" })]);
    assert.equal(latestScore(s).stillBeingMarked, true);
  });

  test("with nothing marked there is no latest score and no average", () => {
    const s = summarisePractice([set("PENDING"), set("IN_PROGRESS")]);
    assert.equal(latestScore(s), null);
    assert.equal(averageScore(s), null);
  });

  test("the average is the mean of each set's own percentage, rounded down", () => {
    // 1/4 = 25%, 3/3 = 100%, 2/3 = 66.7% -> 63.9 -> 63
    const s = summarisePractice([done(1, 4, "2026-09-01T10:00:00Z"), done(3, 3, "2026-09-02T10:00:00Z"), done(2, 3, "2026-09-03T10:00:00Z")]);
    assert.deepEqual(averageScore(s), { percent: 63, sets: 3 });
  });

  test("a set with no marks to earn is left out of the average, not counted as zero", () => {
    const s = summarisePractice([done(0, 0, "2026-09-01T10:00:00Z"), done(1, 2, "2026-09-02T10:00:00Z")]);
    assert.deepEqual(averageScore(s), { percent: 50, sets: 1 });
  });

  test("a set still waiting for a teacher's marks is not a marked set: it is left out of the average", () => {
    // 2/5 so far, with written answers unmarked, must not pull 4/4 down to 70%.
    const waiting = done(2, 5, "2026-09-03T10:00:00Z", { reviewStatus: "PENDING_REVIEW" });
    const s = summarisePractice([done(4, 4, "2026-09-01T10:00:00Z"), waiting]);
    assert.deepEqual(averageScore(s), { percent: 100, sets: 1 });
    assert.equal(stillBeingMarked(waiting), true);
    assert.equal(stillBeingMarked(set("PENDING")), false);
    // Only waiting sets: no average at all, not 40%.
    assert.equal(averageScore(summarisePractice([waiting])), null);
    // Marked by a teacher: back in.
    const marked = done(4, 5, "2026-09-04T10:00:00Z", { reviewStatus: "FINALISED" });
    assert.deepEqual(averageScore(summarisePractice([marked])), { percent: 80, sets: 1 });
  });
});

describe("studentNextStep", () => {
  test("still loading: nothing to say yet", () => {
    assert.equal(studentNextStep({ kind: "loading" }), null);
  });

  test("the list could not be read: says so, and never claims there is nothing to do", () => {
    const step = studentNextStep({ kind: "error" });
    assert.match(step.title, /couldn't check/);
    assert.doesNotMatch(`${step.title} ${step.body}`, /nothing to do|caught up|on its way/i);
    assert.deepEqual(step.action, { href: PRACTICE_LIST_HREF, label: `Open ${PRACTICE_LIST_NAME}` });
  });

  test("nothing assigned yet: says so, with no action and no promise that anything is coming", () => {
    const step = studentNextStep({ kind: "ready", summary: summarisePractice([]) });
    assert.equal(step.action, undefined);
    assert.equal(step.title, "No practice assigned yet");
    assert.doesNotMatch(`${step.title} ${step.body}`, /on its way|soon|today|tomorrow/i);
  });

  test("an open set comes first, by name, and goes straight to it", () => {
    const open = set("IN_PROGRESS", { title: "Place Value" });
    const step = studentNextStep({ kind: "ready", summary: summarisePractice([set("PENDING"), open, set("PENDING")]) });
    assert.equal(step.title, "Pick up where you left off");
    assert.match(step.body, /You started Place Value\./);
    assert.match(step.body, /2 more are waiting after that\.$/);
    assert.deepEqual(step.action, { href: `${PRACTICE_LIST_HREF}/${open.assignmentTargetId}`, label: "Continue Practice" });
  });

  test("one new set: singular, with its length when it has one", () => {
    const fresh = set("PENDING", { title: "Rounding", minutes: 10 });
    const step = studentNextStep({ kind: "ready", summary: summarisePractice([fresh]) });
    assert.equal(step.title, "One practice set is ready for you");
    assert.equal(step.body, "Next up: Rounding, about 10 minutes.");
    assert.equal(step.action.label, "Start Practice");
  });

  test("several new sets: counted, and the rest mentioned with the right verb", () => {
    const two = studentNextStep({ kind: "ready", summary: summarisePractice([set("PENDING", { title: "A" }), set("PENDING", { title: "B" })]) });
    assert.equal(two.title, "2 practice sets are ready for you");
    assert.equal(two.body, "Next up: A. 1 more is waiting after that.");
  });

  test("everything done: singular and plural both read as sentences", () => {
    const one = studentNextStep({ kind: "ready", summary: summarisePractice([done(1, 1, "2026-09-01T10:00:00Z")]) });
    assert.equal(one.title, "You're all caught up");
    assert.match(one.body, /^The practice set your teacher has assigned is done\./);
    const three = studentNextStep({ kind: "ready", summary: summarisePractice([done(1, 1, "a"), done(1, 1, "b"), done(1, 1, "c")]) });
    assert.match(three.body, /^All 3 practice sets your teacher has assigned are done\./);
    // The list is read when a page opens: nothing is promised "the moment" it is assigned.
    assert.doesNotMatch(three.body, /the moment/);
    assert.deepEqual(three.action, { href: PRACTICE_LIST_HREF, label: "See Your Results" });
  });

  test("no sentence carries a raw value", () => {
    const cases = [{ kind: "error" }, { kind: "ready", summary: summarisePractice([]) }, { kind: "ready", summary: summarisePractice([set("PENDING")]) }, { kind: "ready", summary: summarisePractice([done(1, 2, "x")]) }];
    for (const load of cases) {
      const step = studentNextStep(load);
      assert.doesNotMatch(`${step.title} ${step.body}`, /undefined|null|NaN|\[object/);
    }
  });
});

describe("answerState, answerMarks and resultTally", () => {
  test("automatic marking: right, wrong, or not marked yet", () => {
    assert.equal(answerState({ isCorrect: true, manualScore: null, maxScore: 1 }), "correct");
    assert.equal(answerState({ isCorrect: false, manualScore: null, maxScore: 1 }), "incorrect");
    assert.equal(answerState({ isCorrect: null, manualScore: null, maxScore: 3 }), "pending");
    assert.equal(answerState({ isCorrect: null, maxScore: 3 }), "pending");
  });

  test("a teacher's part marks are part marks, not 'incorrect'", () => {
    // The server stores is_correct as "full marks or not" for a marked answer.
    assert.equal(answerState({ isCorrect: false, manualScore: 2, maxScore: 3 }), "partial");
    assert.equal(answerState({ isCorrect: true, manualScore: 3, maxScore: 3 }), "correct");
    assert.equal(answerState({ isCorrect: false, manualScore: 0, maxScore: 3 }), "incorrect");
  });

  test("automatic part marks (a required unit missing) are part marks, not 'incorrect'", () => {
    assert.equal(answerState({ isCorrect: false, autoScore: 2, manualScore: null, maxScore: 3 }), "partial");
    assert.equal(answerState({ isCorrect: false, autoScore: 0, manualScore: null, maxScore: 3 }), "incorrect");
    assert.equal(answerState({ isCorrect: true, autoScore: 3, manualScore: null, maxScore: 3 }), "correct");
    // Without the score (an older server) it reads as before.
    assert.equal(answerState({ isCorrect: false, manualScore: null, maxScore: 3 }), "incorrect");
  });

  test("where part marks came from", () => {
    const auto = { isCorrect: false, autoScore: 1, manualScore: null, maxScore: 2 };
    const teacher = { isCorrect: false, autoScore: null, manualScore: 1, maxScore: 2 };
    const wrong = { isCorrect: false, autoScore: 0, manualScore: null, maxScore: 2 };
    assert.equal(partMarksHint([wrong]), "None");
    assert.equal(partMarksHint([teacher, wrong]), "From your teacher");
    assert.equal(partMarksHint([auto]), "The reason is below");
    assert.equal(partMarksHint([auto, teacher]), "Some from your teacher");
  });

  test("the answer key is shown with its unit when the unit counts", () => {
    assert.equal(correctAnswerText({ correctAnswer: "250", answerUnitLabel: "grams" }), "250 grams");
    assert.equal(correctAnswerText({ correctAnswer: " 1,250 ", answerUnitLabel: "rupees" }), "1,250 rupees");
    assert.equal(correctAnswerText({ correctAnswer: "2.5", answerUnitLabel: "kilograms" }), "2.5 kilograms");
    // A key that already says its unit, or is not a number, is left alone.
    assert.equal(correctAnswerText({ correctAnswer: "1.5 m", answerUnitLabel: "centimetres" }), "1.5 m");
    assert.equal(correctAnswerText({ correctAnswer: "2 kg 50 g", answerUnitLabel: "grams" }), "2 kg 50 g");
    assert.equal(correctAnswerText({ correctAnswer: "250", answerUnitLabel: null }), "250");
    assert.equal(correctAnswerText({ correctAnswer: "250" }), "250");
    assert.equal(correctAnswerText({ correctAnswer: null, answerUnitLabel: "grams" }), null);
  });

  test("the marks an answer earned: the teacher's if there are any, else automatic, else none yet", () => {
    assert.equal(answerMarks({ autoScore: null, manualScore: 2 }), 2);
    assert.equal(answerMarks({ autoScore: 1, manualScore: null }), 1);
    assert.equal(answerMarks({ autoScore: 0 }), 0);
    assert.equal(answerMarks({ autoScore: null, manualScore: null }), null);
  });

  test("the tally adds up to the number of answers", () => {
    const answers = [
      { isCorrect: true, manualScore: null, maxScore: 1 },
      { isCorrect: false, manualScore: null, maxScore: 1 },
      { isCorrect: false, manualScore: 1, maxScore: 3 },
      { isCorrect: null, manualScore: null, maxScore: 3 },
      { isCorrect: true, manualScore: 3, maxScore: 3 },
    ];
    const tally = resultTally(answers);
    assert.deepEqual(tally, { correct: 2, partial: 1, incorrect: 1, pending: 1 });
    assert.equal(tally.correct + tally.partial + tally.incorrect + tally.pending, answers.length);
  });
});

describe("attemptsLeft, scorePercent, resultSentence, setWord", () => {
  test("attempts left counts a teacher's extra ones and never goes below zero", () => {
    assert.equal(attemptsLeft({ maxAttempts: 3, bonusAttempts: 0, attemptsUsed: 1 }), 2);
    assert.equal(attemptsLeft({ maxAttempts: 3, bonusAttempts: 1, attemptsUsed: 3 }), 1);
    assert.equal(attemptsLeft({ maxAttempts: 3, bonusAttempts: 0, attemptsUsed: 3 }), 0);
    assert.equal(attemptsLeft({ maxAttempts: 1, bonusAttempts: 0, attemptsUsed: 4 }), 0);
  });

  test("a percentage is whole, and there is none of nothing", () => {
    assert.equal(scorePercent(2, 3), 66); // rounded down, as My Progress and the Weekly Report
    assert.equal(scorePercent(6, 9), 66);
    assert.equal(scorePercent(1, 3), 33);
    assert.equal(scorePercent(0, 5), 0);
    assert.equal(scorePercent(5, 5), 100);
    assert.equal(scorePercent(0, 0), null);
  });

  test("a score still being marked is called so far", () => {
    const line = resultSentence({ reviewStatus: "PENDING_REVIEW", finalScore: 2, maxScore: 5 });
    assert.match(line, /so far\.$/);
  });

  test("a score a teacher has marked says who marked it", () => {
    assert.match(resultSentence({ reviewStatus: "FINALISED", finalScore: 4, maxScore: 5 }), /^Your teacher has marked your written answers\./);
    // #163: reviewed automatic marks on a set with no written answers.
    assert.match(
      resultSentence({ reviewStatus: "FINALISED", finalScore: 5, maxScore: 6, answers: [{ autoScore: 0 }, { autoScore: 3 }] }),
      /^Your teacher has checked your marks\./,
    );
    assert.match(
      resultSentence({ reviewStatus: "FINALISED", finalScore: 5, maxScore: 6, answers: [{ autoScore: null }, { autoScore: 3 }] }),
      /^Your teacher has marked your written answers\./,
    );
  });

  test("no result is called final, or said to be unable to go down: a teacher can change a mark", () => {
    for (const reviewStatus of ["PENDING_REVIEW", "FINALISED", "AUTO_FINALISED"]) {
      for (const finalScore of [0, 2, 5]) {
        assert.doesNotMatch(resultSentence({ reviewStatus, finalScore, maxScore: 5 }), /final|only go up/i);
      }
    }
  });

  test("full marks is full marks, whoever marked it", () => {
    assert.equal(resultSentence({ reviewStatus: "AUTO_FINALISED", finalScore: 5, maxScore: 5 }), "Full marks. Every answer right.");
    assert.equal(resultSentence({ reviewStatus: "FINALISED", finalScore: 5, maxScore: 5 }), "Full marks. Every answer right.");
  });

  test("an automatically marked set with misses points at the answers", () => {
    assert.match(resultSentence({ reviewStatus: "AUTO_FINALISED", finalScore: 2, maxScore: 3 }), /shows the correct answer/);
  });

  test("set or sets", () => {
    assert.equal(setWord(1), "set");
    assert.equal(setWord(0), "sets");
    assert.equal(setWord(2), "sets");
  });

  test("the list has one name", () => {
    assert.equal(PRACTICE_LIST_NAME, "Daily Practice");
    assert.equal(STATUS_LABEL.PENDING, "Not Started");
  });
});

describe("answerPresentation", () => {
  const greatest = {
    questionType: "Single Select",
    options: { A: "3,05,000", B: "3,50,000", C: "5,03,000", D: "" },
    responseText: "A",
    correctAnswer: "C",
  };

  test("a select answer is drawn on its options, with what was picked and what was right", () => {
    const shown = answerPresentation(greatest, true);
    assert.equal(shown.kind, "options");
    assert.equal(shown.answered, true);
    // An empty option is not an option.
    assert.deepEqual(
      shown.options.map((o) => [o.letter, o.text, o.chosen, o.correct]),
      [
        ["A", "3,05,000", true, false],
        ["B", "3,50,000", false, false],
        ["C", "5,03,000", false, true],
      ],
    );
  });

  test("the right answer is never marked while it may not be shown", () => {
    const shown = answerPresentation(greatest, false);
    assert.equal(shown.kind, "options");
    assert.ok(shown.options.every((o) => o.correct === false));
    assert.equal(shown.options[0].chosen, true);
  });

  test("multi select reads every letter, in any case and spacing", () => {
    const shown = answerPresentation(
      { questionType: "Multi Select", options: { A: "2", B: "3", C: "4", D: "9" }, responseText: " a , c", correctAnswer: "A,D" },
      true,
    );
    assert.equal(shown.kind, "options");
    assert.deepEqual(shown.options.filter((o) => o.chosen).map((o) => o.letter), ["A", "C"]);
    assert.deepEqual(shown.options.filter((o) => o.correct).map((o) => o.letter), ["A", "D"]);
  });

  test("an unanswered select question still shows its options and the right one", () => {
    const shown = answerPresentation({ ...greatest, responseText: null }, true);
    assert.equal(shown.kind, "options");
    assert.equal(shown.answered, false);
    assert.deepEqual(shown.options.filter((o) => o.correct).map((o) => o.letter), ["C"]);
  });

  test("an ordering answer becomes the things that were ordered", () => {
    const ordering = { questionType: "Ordering", options: { A: "45,210", B: "4,521", C: "4,52,100" }, responseText: "A;B;C", correctAnswer: "B;A;C" };
    assert.deepEqual(answerPresentation(ordering, true), {
      kind: "sequence",
      yours: ["45,210", "4,521", "4,52,100"],
      right: ["4,521", "45,210", "4,52,100"],
    });
    assert.deepEqual(answerPresentation(ordering, false), { kind: "sequence", yours: ["45,210", "4,521", "4,52,100"], right: null });
    assert.deepEqual(answerPresentation({ ...ordering, responseText: "" }, true), {
      kind: "sequence",
      yours: null,
      right: ["4,521", "45,210", "4,52,100"],
    });
  });

  test("anything that cannot be read with certainty is shown as stored", () => {
    // No options sent (an older server), or a type with none.
    assert.deepEqual(answerPresentation({ questionType: "Single Select", responseText: "A", correctAnswer: "B" }, true), { kind: "text" });
    assert.deepEqual(answerPresentation({ ...greatest, questionType: undefined }, true), { kind: "text" });
    assert.deepEqual(answerPresentation({ questionType: "Numeric Entry", options: {}, responseText: "99250", correctAnswer: "99250" }, true), { kind: "text" });
    assert.deepEqual(answerPresentation({ questionType: "Constructed Response", options: { A: "x" }, responseText: "Because…", correctAnswer: "" }, true), { kind: "text" });
    // A key or an answer naming something that is not one of the options.
    assert.deepEqual(answerPresentation({ ...greatest, correctAnswer: "E" }, true), { kind: "text" });
    assert.deepEqual(answerPresentation({ ...greatest, responseText: "5,03,000" }, true), { kind: "text" });
    // An ordering key written as the values themselves.
    assert.deepEqual(
      answerPresentation({ questionType: "Ordering", options: { A: "12", B: "15" }, responseText: "A;B", correctAnswer: "12;15" }, true),
      { kind: "text" },
    );
  });
});

describe("an answer in parts (#160)", () => {
  test("the boxes of an answer in parts, each filled to its end, still fit the longest answer (NEW-B2C-34)", () => {
    assert.equal(longestPart(1), ANSWER_MAX);
    for (let count = 2; count <= 12; count += 1) {
      const joined = joinParts(Array.from({ length: count }, () => "1".repeat(longestPart(count))));
      assert.ok(joined.length <= ANSWER_MAX, `${count} boxes hold ${joined.length}`);
      assert.ok(joined.length > ANSWER_MAX - count, `${count} boxes hold only ${joined.length}`);
    }
  });

  test("boxes from what is saved, and back", () => {
    assert.deepEqual(splitParts("", 2), ["", ""]);
    assert.deepEqual(splitParts("94;", 2), ["94", ""]);
    assert.deepEqual(splitParts("94;385", 2), ["94", "385"]);
    assert.equal(joinParts(["94", "385"]), "94;385");
    assert.equal(joinParts(["1 ", "38;5"]), "1 ;385");
    assert.equal(joinParts(["", " "]), "");
    assert.equal(joinParts(["", "385"]), ";385");
  });

  test("shown with a space, a blank box as a dash", () => {
    assert.equal(partsText("21310;22410"), "21310; 22410");
    assert.equal(partsText(";385"), "—; 385");
    assert.equal(partsText("East"), "East");
    assert.equal(correctAnswerText({ correctAnswer: "94;385", questionType: "Text Entry" }), "94; 385");
    assert.equal(partsText("add;\nthen;", "Constructed Response"), "add;\nthen;");
    assert.equal(partsComplete("94;", 2), false);
    assert.equal(partsComplete("94;385", 2), true);
  });
});

describe("the confirmation before Submit Practice (A-041)", () => {
  const pdf = { id: "f1" };

  test("how many are answered, and how many have nothing in them", () => {
    assert.deepEqual(
      practiceAnsweredCount([
        { value: "7" },
        { value: "" },
        { value: "   " },
        { value: "9;" },
        { attachment: pdf, teacherMarked: true },
        { attachment: pdf, teacherMarked: false },
      ]),
      { answered: 3, blank: 3, total: 6 },
    );
  });

  test("an empty set counts to nothing rather than dividing by it", () => {
    assert.deepEqual(practiceAnsweredCount([]), { answered: 0, blank: 0, total: 0 });
  });

  test("the warning names the count and is never a scolding", () => {
    assert.equal(blankWarning(0), null);
    assert.equal(blankWarning(-1), null);
    assert.equal(blankWarning(1), "1 question has nothing in it. A question left blank gets no marks.");
    assert.equal(blankWarning(4), "4 questions have nothing in them. A question left blank gets no marks.");
  });
});

describe("a key the result holds back (A-043)", () => {
  const wrong = (extra) => ({ isCorrect: false, autoScore: 0, maxScore: 3, manualScore: null, ...extra });

  test("keyShown is false only when the key is not there", () => {
    assert.equal(keyShown({ correctAnswer: "Because the halves are equal" }), true);
    // A key can legitimately be an empty string; what is withheld is null.
    assert.equal(keyShown({ correctAnswer: "" }), true);
    assert.equal(keyShown({ correctAnswer: null }), false);
    assert.equal(keyShown({}), false);
  });

  test("the hint under Incorrect promises only what is actually below", () => {
    assert.equal(incorrectHint([]), "None");
    assert.equal(incorrectHint([{ isCorrect: true, autoScore: 3, maxScore: 3, correctAnswer: "x" }]), "None");
    // One wrong answer with its key: as before.
    assert.equal(incorrectHint([wrong({ correctAnswer: "7" })]), "The correct answer is below");
    assert.equal(
      incorrectHint([wrong({ correctAnswer: "7" }), wrong({ correctAnswer: "8" })]),
      "The correct answers are below",
    );
    // A blank, marked wrong, with its key held back: there is nothing below,
    // and saying there is would send the child looking for it.
    assert.equal(incorrectHint([wrong({ correctAnswer: null })]), "Shown when your attempts are used up");
    assert.equal(
      incorrectHint([wrong({ correctAnswer: "7" }), wrong({ correctAnswer: null })]),
      "Some correct answers are below",
    );
  });
});

// Phase 6 rehearsal, issues 1 and 2 (21 Dec 2026).
describe("a result with keys held back, and a try the teacher gave", () => {
  const right = { isCorrect: true, autoScore: 1, maxScore: 1, correctAnswer: "A" };
  const wrongShown = { isCorrect: false, autoScore: 0, maxScore: 1, correctAnswer: "B" };
  const blankHeld = { isCorrect: false, autoScore: 0, maxScore: 3, correctAnswer: null };
  const base = { reviewStatus: "AUTO_FINALISED", finalScore: 1, maxScore: 5, maxAttempts: 3, bonusAttempts: 0 };

  test("the sentence says when the correct answers will show", () => {
    assert.equal(
      resultSentence({ ...base, attemptsUsed: 2, answers: [right, blankHeld, blankHeld] }),
      "Look through what you missed below. The correct answers show once your attempts are used up.",
    );
    assert.equal(
      resultSentence({ ...base, attemptsUsed: 2, answers: [right, wrongShown, blankHeld] }),
      "Look through what you missed below. Some correct answers show once your attempts are used up.",
    );
    // Nothing held back: as before.
    assert.equal(
      resultSentence({ ...base, attemptsUsed: 2, answers: [right, wrongShown] }),
      "Look through what you missed below. Each one shows the correct answer.",
    );
  });

  test("no key is promised for later when there is no later", () => {
    assert.equal(
      resultSentence({ ...base, attemptsUsed: 3, answers: [right, blankHeld] }),
      "Look through what you missed below.",
    );
  });

  test("an answer whose key wasn't sent at all says nothing either way", () => {
    assert.equal(
      resultSentence({ ...base, attemptsUsed: 1, answers: [right, { isCorrect: false, autoScore: 0, maxScore: 1 }] }),
      "Look through what you missed below. Each one shows the correct answer.",
    );
  });

  function granted(extra = {}) {
    const item = set("COMPLETED", {
      title: extra.title ?? "Application E",
      latestAttempt: { id: "att-g", attemptNumber: 3, status: "EVALUATED", evaluation: null },
    });
    item.bonusAttempts = 1;
    return Object.assign(item, extra.item ?? {});
  }

  test("a granted try is found, and only while it is free", () => {
    assert.equal(grantedTryLeft(granted()), true);
    // Every attempt used, the granted one too.
    assert.equal(grantedTryLeft(granted({ item: { latestAttempt: { id: "x", attemptNumber: 4, status: "EVALUATED", evaluation: null } } })), false);
    // No grant: an ordinary set with attempts left keeps View Result alone.
    const ordinary = granted();
    ordinary.bonusAttempts = 0;
    ordinary.latestAttempt = { id: "y", attemptNumber: 1, status: "EVALUATED", evaluation: null };
    assert.equal(grantedTryLeft(ordinary), false);
    // The try is under way: not offered again.
    assert.equal(grantedTryLeft(granted({ item: { latestAttempt: { id: "z", attemptNumber: 4, status: "IN_PROGRESS", evaluation: null } } })), false);
    assert.equal(grantedTryLeft(granted({ item: { status: "IN_PROGRESS" } })), false);
  });

  test("the row still opens the result; Try Again starts the next attempt", () => {
    const item = granted();
    assert.equal(practiceAction(item).label, "View Result");
    assert.equal(tryAgainHref(item), `${PRACTICE_LIST_HREF}/${item.assignmentTargetId}`);
  });

  test("the counts don't change, and the dashboard names the try", () => {
    const item = granted({ title: "Application E" });
    const summary = summarisePractice([item]);
    assert.equal(summary.completed.length, 1);
    assert.deepEqual(summary.extraTries, [item]);
    const step = studentNextStep({ kind: "ready", summary });
    assert.equal(step.title, "Your teacher gave you another try");
    assert.equal(step.body, "You can have another go at Application E.");
    assert.deepEqual(step.action, { href: tryAgainHref(item), label: "Try Again" });
  });

  test("a set already open still comes first; what is waiting is counted in full", () => {
    const open = set("IN_PROGRESS", { title: "Open Set" });
    assert.equal(studentNextStep({ kind: "ready", summary: summarisePractice([granted(), open]) }).title, "Pick up where you left off");
    const waiting = [set("PENDING"), set("PENDING")];
    const step = studentNextStep({ kind: "ready", summary: summarisePractice([granted({ title: "Application E" }), ...waiting]) });
    assert.equal(step.body, "You can have another go at Application E. 2 more are waiting after that.");
  });
});
