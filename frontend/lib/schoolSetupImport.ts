/**
 * How long the School Setup import may take, and what the screen says about
 * it (Phase 5 Batch 3, NEW-P5-3, 15 Dec 2026).
 *
 * Every request waits at most 90 seconds (lib/api.ts). An import of a large
 * workbook can need longer on the server Krama runs on today: measured in the
 * sandbox after Batch 3, 500 people took 9 s and 2,000 (the most a workbook
 * may hold) 38 s. On production's processor that is an estimated 1 and 4
 * minutes (5 to 7 times the sandbox, measured on 14 Dec 2026 with a PDF).
 * Before Batch 3, 500 people took 143 s in the sandbox. When the browser stopped
 * waiting, the import still finished, but the new people's first passwords
 * were never shown. So the import alone waits up to ten minutes (twice the
 * estimate for the largest workbook), the screen says that a large workbook
 * can take a few minutes, and if the wait ever runs out the admin is told
 * what to do rather than to try again.
 */

/** The import request's own wait, in milliseconds. Render lets a response
 * take up to 100 minutes, so the browser is the only limit. */
export const IMPORT_TIMEOUT_MS = 10 * 60 * 1000;

/** Shown in step 3 of School Setup, to the School Admin and the Super Admin
 * (both run the import). */
export const IMPORT_WAIT_NOTE =
  "A large workbook can take a few minutes to import. Keep this page open until the slips appear.";

/** Shown if the browser stops waiting for the import. The import is one
 * transaction on the server, so it either finished in full or made nothing;
 * importing again only adds the rows not yet on Krama. The slips of a
 * finished import were in the answer that never arrived, so New Slips is the
 * way to print students' slips; it makes none for teachers, so each new
 * teacher's first password comes from Reset Password (R5-3, Phase 5
 * re-audit). */
export const IMPORT_TIMED_OUT =
  "The import is taking longer than this page can wait, and it may still finish. In a few minutes, refresh this page and look under Sections: if the new people are there, use New Slips on each of their sections to print students' slips, and Reset Password on each new teacher under Teachers & Students. If they are not there, import the workbook again.";
