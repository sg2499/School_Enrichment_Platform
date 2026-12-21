/** Curriculum Studio's pure helpers (#212): counts, dates and where a calendar entry stands. Unit tested. */
import type { SchoolCurriculumMapEntry } from "@/types/curriculum";
import { formatInIndia } from "@/lib/dates";

/** "1 lesson", "12 lessons". */
export function countOf(count: number, noun: string, plural = `${noun}s`): string {
  return `${count.toLocaleString("en-IN")} ${count === 1 ? noun : plural}`;
}

/** "2026-09-14" -> "14 Sep 2026", read as a local date (not UTC midnight). */
export function formatPlannedDay(value: string | null): string | null {
  if (!value) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  if (!match) return value;
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return formatInIndia(date, { day: "numeric", month: "short", year: "numeric" });
}

/** Local YYYY-MM-DD, so "running now" is judged on the viewer's own day. */
export function todayIso(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export type MapTiming = "running" | "upcoming" | "finished" | "undated";

/** Where a calendar entry stands today. */
export function mapTiming(mapping: Pick<SchoolCurriculumMapEntry, "plannedStartDate" | "plannedEndDate">, today: string): MapTiming {
  const start = mapping.plannedStartDate;
  const end = mapping.plannedEndDate;
  if (!start) return "undated";
  if (start && start > today) return "upcoming";
  if (end && end < today) return "finished";
  return "running";
}

/** What Publish Chapter did (Phase 6 rehearsal, F2): the skills and practice
 *  sets it published with the chapter, and any sets left in Draft because a
 *  question in them isn't approved yet (Publish Chapter approves nothing). */
export function publishChapterNotice(lessonsPublished: number, activitiesPublished: number, draftSetsLeft: number): string {
  const head =
    lessonsPublished === 0 && activitiesPublished === 0
      ? draftSetsLeft > 0
        ? "Chapter published."
        : "Chapter published. Its skills and practice sets were already live."
      : `Chapter published, with ${[
          lessonsPublished ? countOf(lessonsPublished, "skill") : null,
          activitiesPublished ? countOf(activitiesPublished, "practice set") : null,
        ]
          .filter(Boolean)
          .join(" and ")}.`;
  if (draftSetsLeft <= 0) return head;
  return `${head} ${countOf(draftSetsLeft, "practice set")} ${draftSetsLeft === 1 ? "stays" : "stay"} in Draft until every question in ${draftSetsLeft === 1 ? "it" : "them"} is approved.`;
}

/** What Re-run Checks found for one skill's questions. */
export function recheckNotice(checked: number, flagged: number): string {
  return `Checked ${countOf(checked, "question")} again: ${flagged === 0 ? "none flagged." : `${flagged.toLocaleString("en-IN")} flagged for a look.`}`;
}

/** What Check Again found in a chapter's questions. */
export function repeatsNotice(count: number): string {
  return `Checked just now: ${count === 0 ? "no repeats found." : `${countOf(count, "repeat")} found.`}`;
}
