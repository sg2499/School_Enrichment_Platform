/**
 * Changing who teaches a class from School Setup (#276, Phase 4 Batch 1,
 * 7 Dec 2026): the dates and sentences the change dialog shows. Every
 * teacher-assignment date is an India date (#278), so "today" is today in
 * India, whatever the device's clock says.
 *
 * Kept free of React so tests/unit/teacherChange.test.mjs can run it.
 */
import { SHORT_MONTHS } from "@/lib/dates";

export type ChangeKind = "assign" | "transfer" | "end";

/** Today's date in India, as YYYY-MM-DD. */
export function todayInIndia(now: Date = new Date()): string {
  // en-CA writes dates as YYYY-MM-DD.
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
}

/** "7 Dec 2026", as dates are written on every Krama screen. */
export function formatDay(iso: string): string {
  const [year, month, day] = iso.split("-").map(Number);
  return `${day} ${SHORT_MONTHS[month - 1]} ${year}`;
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
 * The line under a backdated date: what it changes. Since #277 (Phase 4
 * Batch 7, 10 Dec 2026) the teacher of a class now sees and marks all of its
 * practice and mock papers from the start of the school year, whatever the
 * date. The PREVIOUS teacher can no longer set or mark anything in it, and
 * keeps read-only sight of two things: what they set themselves (always,
 * with no date), and what was set in the class while they taught it, up to
 * the day before this date (their own start date to this one, end day
 * excluded). R4-3 (Phase 4 re-audit): the earlier words said they lost sight
 * of everything set from this date on, which is untrue for a backdated
 * change -- they set most of what was set in the gap themselves.
 */
export function backdateWarning(
  kind: ChangeKind,
  {
    date,
    label,
    from,
    to,
    many = false,
  }: { date: string; label: string; from?: string | null; to?: string | null; many?: boolean },
): string {
  const day = formatDay(date);
  // Change Several: label is "these 3 classes", and `from` is empty when
  // they have different teachers.
  const it = many ? "them" : "it";
  const who = from ?? (many ? "each class's current teacher" : "the current teacher");
  if (kind === "end") {
    return `This counts from ${day}: ${who} can no longer set or mark work in ${label}. They keep sight of what they set themselves, and of what was set in ${it} while they taught ${it} before that day, but can't change any of it.`;
  }
  if (kind === "assign") {
    return `This counts from ${day}: ${to ?? "the new teacher"} is recorded as teaching ${label} from that day.`;
  }
  return `This counts from ${day}: ${who} keeps sight of what they set themselves, and of what was set in ${label} while they taught ${it} before that day, but can't change any of it. ${
    to ?? "The new teacher"
  } sees and marks everything set in ${label} this school year.`;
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
 * sentence each, or an empty list when nothing is. Since #277 (10 Dec 2026)
 * the class's next teacher marks it: the new teacher on a change, or the
 * next one assigned after an end.
 */
export function waitingSentences(
  classes: WaitingLine[],
  { kind = "transfer", to = null }: { kind?: ChangeKind; to?: string | null } = {},
): string[] {
  return classes
    .filter((c) => c.waitingPractice + c.waitingPapers > 0)
    .map((c) => {
      const parts = [
        c.waitingPractice ? count(c.waitingPractice, "practice attempt", "practice attempts") : null,
        c.waitingPapers ? count(c.waitingPapers, "mock paper", "mock papers") : null,
      ].filter(Boolean);
      const total = c.waitingPractice + c.waitingPapers;
      const pronoun = total === 1 ? "it" : "them";
      // NEW-P4-4: until a teacher is assigned, the school admin marks it on
      // Unassigned Marking.
      const who =
        kind === "end"
          ? ` The next teacher you assign marks ${pronoun}. Until then, ${total === 1 ? "it is" : "they are"} on Unassigned Marking.`
          : ` ${to ?? "The new teacher"} marks ${pronoun} after the change.`;
      return `In ${c.label}, ${parts.join(" and ")} ${total === 1 ? "is" : "are"} still waiting for marks.${who}`;
    });
}

/** "5A Mathematics", as a school names a class taught. */
export function classLabel(className: string, section: string, subject: string): string {
  return `${className}${section} ${subject}`;
}
