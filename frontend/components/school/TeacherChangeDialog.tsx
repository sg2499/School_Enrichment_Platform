"use client";

/**
 * Who teaches a class, changed from School Setup's Sections (#276, Phase 4
 * Batch 1, 7 Dec 2026): give a subject with no teacher a teacher, move one
 * class or several to another teacher, or end a class with no successor.
 *
 * Dates are India dates (#278): today by default, never in the future,
 * never before the class's own start (or, for a new teacher, before the
 * previous one finished). A date before today changes whose practice is
 * whose from then on, so it is spelled out and needs a tick. Before a move
 * or an end, the dialog says what is still waiting for marks in those
 * classes.
 */
import { useEffect, useMemo, useState } from "react";
import { api, describeApiError } from "@/lib/api";
import {
  backdateWarning,
  dateProblem,
  formatDay,
  isBackdated,
  latestOf,
  todayInIndia,
  waitingSentences,
  type ChangeKind,
} from "@/lib/teacherChange";
import { lastYearSentences } from "@/lib/markingWithoutTeacher";
import { AlertBanner } from "@/components/ui/AlertBanner";
import { Button } from "@/components/ui/Button";
import { SelectField, TextField } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import type { SectionTeacher, TeacherOption, WaitingClass } from "@/types/schoolSetup";

/** A class someone teaches now, with the label a school uses for it. */
export interface TaughtClass extends SectionTeacher {
  label: string;
}

/** A subject with no teacher, in one section. */
export interface OpenSubject {
  label: string;
  section: string;
  classLevelId: string;
  boardCourseId: string;
  earliestStart: string | null;
}

export type TeacherChange =
  | { kind: "assign"; subject: OpenSubject }
  | { kind: "transfer"; classes: TaughtClass[] }
  | { kind: "end"; taught: TaughtClass };

/** Server answers that mean the table on screen is out of date. */
const CHANGED_SINCE = new Set(["ASSIGNMENTS_CHANGED", "ASSIGNMENT_ALREADY_ENDED", "SECTION_ALREADY_ASSIGNED"]);

function titleFor(change: TeacherChange): string {
  if (change.kind === "assign") return `Assign a Teacher to ${change.subject.label}`;
  if (change.kind === "end") return `End ${change.taught.label} Without a Successor`;
  return change.classes.length === 1 ? `Change the Teacher of ${change.classes[0].label}` : `Change the Teacher of ${change.classes.length} Classes`;
}

export function TeacherChangeDialog({
  change,
  teachers,
  schoolId,
  onClose,
  onDone,
  onChangedSince,
}: {
  change: TeacherChange | null;
  teachers: TeacherOption[];
  schoolId?: string;
  onClose: () => void;
  /** After a change is saved, with a sentence saying what changed. */
  onDone: (message: string) => void;
  /** The table is out of date (someone else changed a class): reload it. */
  onChangedSince: () => void;
}) {
  const today = todayInIndia();
  const [teacherId, setTeacherId] = useState("");
  const [date, setDate] = useState(today);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [waiting, setWaiting] = useState<WaitingClass[] | null>(null);
  const [waitingFailed, setWaitingFailed] = useState(false);

  const kind: ChangeKind | null = change?.kind ?? null;
  const classes = useMemo(
    () => (change?.kind === "transfer" ? change.classes : change?.kind === "end" ? [change.taught] : []),
    [change],
  );
  const latestStart = latestOf(classes.map((c) => c.startDate));
  // A class set before Phase 4 to start on a later date has not begun: ending
  // it today ends it on its own start, so today is offered (the server does this).
  const earliest =
    change?.kind === "assign"
      ? change.subject.earliestStart
      : change?.kind === "end" && latestStart && latestStart > today
        ? null
        : latestStart;
  // A teacher who already teaches one of the chosen classes can't be given it again.
  const holders = new Set(classes.map((c) => c.teacherId));
  const choices = teachers.filter((t) => !holders.has(t.id));
  const chosen = teachers.find((t) => t.id === teacherId) ?? null;
  const currentNames = Array.from(new Set(classes.map((c) => c.fullName)));
  const fromName = currentNames.length === 1 ? currentNames[0] : null;
  const label =
    change?.kind === "assign" ? change.subject.label : classes.length === 1 ? classes[0].label : `these ${classes.length} classes`;

  // A fresh form each time the dialog opens; the waiting counts for a move or an end.
  useEffect(() => {
    if (!change) return;
    setTeacherId("");
    setDate(todayInIndia());
    setConfirmed(false);
    setProblem(null);
    setWaiting(null);
    setWaitingFailed(false);
    if (change.kind === "assign") return;
    let live = true;
    const ids = change.kind === "end" ? [change.taught.assignmentId] : change.classes.map((c) => c.assignmentId);
    api
      .get<{ classes: WaitingClass[] }>("/teacher-assignments/waiting", { params: { ids }, paramsSerializer: { indexes: null } })
      .then(({ data }) => live && setWaiting(data.classes))
      .catch(() => live && setWaitingFailed(true));
    return () => {
      live = false;
    };
  }, [change]);

  if (!change || !kind) return null;

  const dateIssue = dateProblem(date, { today, earliest });
  const backdated = !dateIssue && isBackdated(date, today);
  const needsTeacher = kind !== "end";
  const ready = !busy && !dateIssue && (!needsTeacher || chosen) && (!backdated || confirmed);
  const sentences = waiting ? waitingSentences(waiting, { kind, to: chosen?.fullName ?? null }) : [];
  // NEW-P4-4: last school year's work still waiting in these classes, which
  // no new teacher can mark -- so this never says "Nothing is waiting" while
  // Unassigned Marking holds it.
  const listed = waiting ? lastYearSentences(waiting) : [];

  async function save() {
    if (!change || !ready) return;
    setBusy(true);
    setProblem(null);
    try {
      if (change.kind === "assign") {
        await api.post("/teacher-assignments", {
          schoolId,
          teacherId,
          classLevelId: change.subject.classLevelId,
          section: change.subject.section,
          boardCourseId: change.subject.boardCourseId,
          startDate: date,
        });
        onDone(`${chosen?.fullName} now teaches ${change.subject.label}, from ${formatDay(date)}.`);
      } else if (change.kind === "end") {
        await api.post(`/teacher-assignments/${change.taught.assignmentId}/end`, { endDate: date });
        onDone(`${change.taught.label} has no teacher from ${formatDay(date)}. Assign one from its row when you are ready.`);
      } else if (change.classes.length === 1) {
        await api.post(`/teacher-assignments/${change.classes[0].assignmentId}/transfer`, {
          newTeacherId: teacherId,
          transferDate: date,
        });
        onDone(`${chosen?.fullName} now teaches ${change.classes[0].label}, from ${formatDay(date)}.`);
      } else {
        await api.post("/teacher-assignments/transfer-many", {
          assignmentIds: change.classes.map((c) => c.assignmentId),
          newTeacherId: teacherId,
          transferDate: date,
        });
        onDone(`${chosen?.fullName} now teaches ${change.classes.length} classes, from ${formatDay(date)}.`);
      }
    } catch (err) {
      const described = describeApiError(err, kind === "end" ? "end this class" : "change who teaches this class");
      setProblem(described.message);
      if (described.code && CHANGED_SINCE.has(described.code)) onChangedSince();
    } finally {
      setBusy(false);
    }
  }

  const action = kind === "assign" ? "Assign Teacher" : kind === "end" ? "End Without a Successor" : "Change Teacher";
  return (
    <Modal
      open
      onClose={onClose}
      size="lg"
      title={titleFor(change)}
      footer={
        <>
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="button"
            variant={kind === "end" ? "danger" : "primary"}
            disabled={!ready}
            loading={busy}
            loadingLabel="Saving"
            onClick={() => void save()}
          >
            {action}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {kind === "transfer" && classes.length > 1 ? (
          <ul className="space-y-1 text-sm text-content" aria-label="Classes to move">
            {classes.map((c) => (
              <li key={c.assignmentId}>
                {c.label} <span className="text-content-subtle">· {c.fullName}</span>
              </li>
            ))}
          </ul>
        ) : kind !== "assign" ? (
          <p className="text-sm text-content-muted">
            {classes[0]?.fullName} teaches {classes[0]?.label} now.
            {kind === "end" ? " The class will have no teacher for this subject until you assign one." : ""}
          </p>
        ) : null}

        {needsTeacher ? (
          choices.length ? (
            <SelectField label="New Teacher" value={teacherId} onChange={(e) => setTeacherId(e.target.value)}>
              <option value="">Choose a teacher</option>
              {choices.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.fullName}
                  {t.code ? ` · ${t.code}` : ""}
                </option>
              ))}
            </SelectField>
          ) : (
            <AlertBanner
              tone="info"
              message={
                teachers.length === 0
                  ? "This school has no active teacher yet. Add one under Teachers & Students, then come back here."
                  : classes.length > 1
                    ? "Every active teacher already teaches one of these classes. Untick that teacher's class, or add a teacher under Teachers & Students."
                    : "There is no other active teacher at this school yet. Add one under Teachers & Students, then come back here."
              }
            />
          )
        ) : null}

        <TextField
          label={kind === "end" ? "No Teacher From" : kind === "assign" ? "Starts On" : "Takes Over On"}
          type="date"
          value={date}
          max={today}
          min={earliest ?? undefined}
          hint={earliest ? `From ${formatDay(earliest)} to today` : "Today or earlier"}
          error={dateIssue ?? undefined}
          onChange={(e) => {
            setDate(e.target.value);
            setConfirmed(false);
          }}
        />

        {backdated ? (
          <label className="flex items-start gap-3 rounded-2xl border border-saffron-300 bg-saffron-50 p-3 text-sm text-content">
            <input
              type="checkbox"
              className="mt-0.5 h-4 w-4 shrink-0 accent-brand-600"
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            <span>
              {backdateWarning(kind, { date, label, from: fromName, to: chosen?.fullName ?? null, many: classes.length > 1 })} Tick to confirm this date.
            </span>
          </label>
        ) : null}

        {kind !== "assign" ? (
          waitingFailed ? (
            <p className="text-sm text-content-subtle">
              We couldn&apos;t check what is waiting for marks in {classes.length === 1 ? "this class" : "these classes"}. You can still go ahead.
            </p>
          ) : waiting === null ? (
            <p className="text-sm text-content-subtle">Checking what is waiting for marks…</p>
          ) : sentences.length || listed.length ? (
            <div className="space-y-1 rounded-2xl bg-surface-muted p-3 text-sm text-content">
              {[...sentences, ...listed].map((s) => (
                <p key={s}>{s}</p>
              ))}
            </div>
          ) : (
            <p className="text-sm text-content-subtle">Nothing is waiting for marks in {classes.length === 1 ? "this class" : "these classes"}.</p>
          )
        ) : null}

        {problem ? <AlertBanner tone="error" message={problem} /> : null}
      </div>
    </Modal>
  );
}
