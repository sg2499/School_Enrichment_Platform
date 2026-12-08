/** Wording for the overview screens (#224). Pure, so it is unit tested. */
import { wholePercent } from "@/lib/percentages";

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The Settings screen's "Locked For" figure (A-021): each kind of account
 *  has its own lock (students 2 minutes, teachers 5, admins 15), so the tile
 *  gives the range. `fallback` is the single figure an older server sends,
 *  used when no rule carries its own. */
export function lockRange(lockMinutes: (number | undefined)[], fallback: number): { value: string; varies: boolean } {
  const known = lockMinutes.filter((m): m is number => typeof m === "number");
  const shortest = known.length ? Math.min(...known) : fallback;
  const longest = known.length ? Math.max(...known) : fallback;
  if (shortest === longest) return { value: plural(longest, "minute"), varies: false };
  return { value: `${shortest} to ${longest} minutes`, varies: true };
}

/** "3 of 4" as a whole-number percent, rounded DOWN -- the one rule for every
 *  percentage, which lives in lib/percentages.ts (A-010); "—" when there is
 *  nothing to divide. */
export function sharePercent(part: number, whole: number): string {
  const percent = wholePercent(part, whole);
  return percent === null ? "—" : `${percent}%`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "12 Nov" from an ISO date ("2026-11-12") or timestamp. "" if it is not a date. */
export function shortDate(iso: string | null | undefined): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso ?? "");
  if (!m) return "";
  const month = MONTHS[Number(m[2]) - 1];
  return month ? `${Number(m[3])} ${month}` : "";
}

/** "5 Oct – 19 Oct", "From 5 Oct", "Until 19 Oct" or "Not scheduled". */
export function dateRange(start: string | null | undefined, end: string | null | undefined): string {
  const a = shortDate(start);
  const b = shortDate(end);
  if (a && b) return `${a} – ${b}`;
  if (a) return `From ${a}`;
  if (b) return `Until ${b}`;
  return "Not scheduled";
}

/** When something happened, in IST: "12 Nov, 3:05 pm". */
export function activityTime(iso: string | null): string {
  if (!iso) return "";
  const t = new Date(iso.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(t.getTime())) return "";
  const ist = new Date(t.getTime() + 5.5 * 3600_000);
  const h = ist.getUTCHours();
  const minutes = String(ist.getUTCMinutes()).padStart(2, "0");
  return `${ist.getUTCDate()} ${MONTHS[ist.getUTCMonth()]}, ${h % 12 || 12}:${minutes} ${h < 12 ? "am" : "pm"}`;
}

export const DIFFICULTY_LABEL: Record<string, string> = { "1": "Easy", "2": "Medium", "3": "Hard", "4": "Challenge" };

/**
 * "Easy 4 · Medium 10", in difficulty order. Questions whose content carries no
 * difficulty are counted as "Not rated" (alone: "Not rated yet"); "No questions
 * yet" only when there are none at all.
 */
export function difficultyLine(byDifficulty: Record<string, number>): string {
  const parts = ["1", "2", "3", "4"]
    .filter((k) => (byDifficulty[k] ?? 0) > 0)
    .map((k) => `${DIFFICULTY_LABEL[k]} ${byDifficulty[k]}`);
  const unrated = Object.entries(byDifficulty)
    .filter(([k]) => !["1", "2", "3", "4"].includes(k))
    .reduce((sum, [, n]) => sum + (n ?? 0), 0);
  if (unrated > 0) parts.push(parts.length ? `Not rated ${unrated}` : "Not rated yet");
  return parts.length ? parts.join(" · ") : "No questions yet";
}

/** A figure as people in India write it: 28431 is "28,431" and 123456 is
 *  "1,23,456" (A-050). Up to two decimals are kept; nothing is padded. */
export function formatCount(n: number): string {
  return n.toLocaleString("en-IN", { maximumFractionDigits: 2 });
}

/** The questions a chapter still needs approved. */
export function waitingApproval(questions: number, approved: number): number {
  return Math.max(0, questions - approved);
}
