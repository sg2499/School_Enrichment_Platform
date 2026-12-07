/**
 * Changing who teaches a class from School Setup (#276, Phase 4 Batch 1,
 * 7 Dec 2026): the dates and sentences the change dialog shows. Every
 * teacher-assignment date is an India date (#278), so "today" is today in
 * India, whatever the device's clock says.
 *
 * Kept free of React so tests/unit/teacherChange.test.mjs can run it.
 */

export type ChangeKind = "assign" | "transfer" | "end";

/** Today's date in India, as YYYY-MM-DD. */
export function todayInIndia(now: Date = new Date()): string {
  // en-CA writes dates as YYYY-MM-DD.
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
}

/** "7 Dec 2026", as dates are written on every Krama screen. */
export function formatDay(iso: string): string {
  const [year, month, day] = iso.split("-").map(Number);
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${day} ${months[month - 1]} ${year}`;
}

/** The latest of the dates given: a change can't take effect before any class's own start. */
export function latestOf(dates: (string | null | undefined)[]): string | null {
  const known = dates.filter((d): d is string => Boolean(d));
  return known.length ? known.reduce((a, b) => (a > b ? a : b)) : null;
}

/** Why a date can't be used, in words, or null when it can. */
export function dateProblem(date: string, { today, earliest }: { today: string; earliest: string | null }): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return "Choose a date.";
  if (date > today) return "This date can't be in the future. Changes take effect from today or an earlier date.";
  if (earliest && date < earliest) return `This date can't be before ${formatDay(earliest)}.`;
  return null;
}

/** A date before today changes who could read the class's work from then on, so it is confirmed. */
export function isBackdated(date: string, today: string): boolean {
  return date < today;
}

/**
 * The line under a backdated date: what moves, and from when. Read access to
 * practice and mock papers follows the dates they were set, so a backdated change hands that
 * period's work to the new teacher (or to no teacher, on an end).
 */
export function backdateWarning(
  kind: ChangeKind,
  { date, label, from, to }: { date: string; label: string; from?: string | null; to?: string | null },
): string {
  const day = formatDay(date);
  if (kind === "end") {
    return `This counts from ${day}: practice and mock papers set in ${label} from that day on will no longer be ${from ?? "the current teacher"}'s to see.`;
  }
  if (kind === "assign") {
    return `This counts from ${day}: ${to ?? "the new teacher"} will see practice set in ${label} from that day on.`;
  }
  return `This counts from ${day}: practice and mock papers set in ${label} from that day on move to ${to ?? "the new teacher"}, and ${
    from ?? "the current teacher"
  } keeps only what was set before it.`;
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

export interface WaitingLine {
  label: string;
  teacherName: string | null;
  waitingPractice: number;
  waitingPapers: number;
}

/**
 * What is still waiting for marks in the classes about to change hands, one
 * sentence each, or an empty list when nothing is. Who marks it after the
 * change is still being decided (#277), so the admin is asked to have the
 * current teacher mark it first where they can.
 */
export function waitingSentences(classes: WaitingLine[]): string[] {
  return classes
    .filter((c) => c.waitingPractice + c.waitingPapers > 0)
    .map((c) => {
      const parts = [
        c.waitingPractice ? count(c.waitingPractice, "practice attempt", "practice attempts") : null,
        c.waitingPapers ? count(c.waitingPapers, "mock paper", "mock papers") : null,
      ].filter(Boolean);
      const total = c.waitingPractice + c.waitingPapers;
      const ask = c.teacherName ? ` Ask ${c.teacherName} to mark ${total === 1 ? "it" : "them"} before the change if you can.` : "";
      return `In ${c.label}, ${parts.join(" and ")} ${total === 1 ? "is" : "are"} still waiting for marks.${ask}`;
    });
}

/** "5A Mathematics", as a school names a class taught. */
export function classLabel(className: string, section: string, subject: string): string {
  return `${className}${section} ${subject}`;
}
