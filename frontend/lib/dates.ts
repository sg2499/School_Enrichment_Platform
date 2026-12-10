/**
 * Dates as Krama writes them on every screen: "14 Sep 2026" (NEW-P4B5-3).
 *
 * Screens format dates with Intl's "en-IN", which gives the Indian order
 * (day, month, year) and the time as "3:05 pm". But browsers on ICU 72 and
 * later spell September "Sept" in "en-IN" (every other month has three
 * letters), while the server's text, the PDFs and the weekly reports write
 * "Sep". So a child could see "Due 14 Sept 2026" beside a weekly report
 * for "21 to 27 Sep 2026". Here the short month always comes from
 * SHORT_MONTHS; the order, separators, time and time zone stay Intl's own.
 *
 * tests/unit/dates.test.mjs refuses an "en-IN" short-month call anywhere
 * else, and a second copy of the month list.
 */

export const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"] as const;

/** Intl "en-IN" formatting, with a short month always written from
 *  SHORT_MONTHS. The month is read in the same time zone as the rest.
 *  An invalid date gives "" rather than a thrown error (Intl throws where
 *  toLocaleDateString wrote "Invalid Date"); callers show their own text.
 *  The text is format()'s own, with only the month word swapped:
 *  formatToParts() can differ in its spaces (a narrow no-break space
 *  before "pm" where format() writes a plain one). */
export function formatInIndia(date: Date, options: Intl.DateTimeFormatOptions): string {
  if (Number.isNaN(date.getTime())) return "";
  const formatter = new Intl.DateTimeFormat("en-IN", options);
  const text = formatter.format(date);
  if (options.month !== "short") return text;
  const written = formatter.formatToParts(date).find((part) => part.type === "month")?.value;
  const month = Number(new Intl.DateTimeFormat("en-US", { month: "numeric", timeZone: options.timeZone }).format(date));
  const wanted = SHORT_MONTHS[month - 1];
  return written && wanted && written !== wanted ? text.replace(written, wanted) : text;
}
