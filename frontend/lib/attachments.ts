/**
 * A child's PDF on an answer (#237, 17 Nov 2026): the checks made before a
 * file leaves the device and the words used about it. The server checks again
 * (a real PDF, 15 pages, no scripts); these checks only save the child a wait.
 * Pure, so tests/unit/attachments.test.mjs covers them.
 */
import type { AnswerAttachment, UploadRule } from "@/types/attachments";

// The server's per-file limit (UPLOAD_MAX_FILE_MB, 10 MB since A-009). If it
// is raised on the server, raise it here too; the server's own refusal
// already names its figure.
export const PDF_MAX_MB = 10;
export const PDF_MAX_BYTES = PDF_MAX_MB * 1024 * 1024;
export const PDF_MAX_PAGES = 15;
export const PDF_LIMITS_NOTE = `A PDF, up to ${PDF_MAX_MB} MB and 15 pages. A scanner app on a phone makes one in a minute.`;

/** Why a chosen file can't be attached, or null when it can. */
export function pdfFileProblem(file: { name: string; type: string; size: number }): string | null {
  const looksLikePdf = file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");
  if (!looksLikePdf) return "Please attach a PDF. A photo can be turned into a PDF with a scanner app.";
  if (file.size <= 0) return "That file is empty. Please choose your PDF again.";
  if (file.size > PDF_MAX_BYTES) return `That file is too big. A PDF can be up to ${PDF_MAX_MB} MB.`;
  return null;
}

export function sizeText(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** A school's uploaded work against its limit, for the Super Admin's
 *  Reports (A-009): "12.3 MB of 500 MB", and a badge from 80 per cent. */
export function storageUse(usedBytes: number, limitBytes: number): { text: string; badge: "Nearly Full" | "Full" | null } {
  const mb = 1024 * 1024;
  const limit = limitBytes > 0 && limitBytes % mb === 0 ? `${limitBytes / mb} MB` : sizeText(limitBytes);
  const text = `${usedBytes > 0 ? sizeText(usedBytes) : "None"} of ${limit}`;
  if (limitBytes <= 0) return { text, badge: null };
  const share = usedBytes / limitBytes;
  return { text, badge: share >= 1 ? "Full" : share >= 0.8 ? "Nearly Full" : null };
}

export function fileSummary(attachment: Pick<AnswerAttachment, "pageCount" | "sizeBytes">): string {
  const pages = `${attachment.pageCount} page${attachment.pageCount === 1 ? "" : "s"}`;
  return `${pages}, ${sizeText(attachment.sizeBytes)}`;
}

/** What the box says it is for. */
export function ruleHeading(rule: UploadRule): string {
  return rule === "REQUIRED" ? "Attach your work (PDF)" : "Attach your working (PDF)";
}

export function ruleHint(rule: UploadRule): string {
  return rule === "REQUIRED"
    ? "This question asks for a drawing or working on paper. Attach it as a PDF to earn full marks."
    : "You can attach your handwritten working. A typed answer is enough on its own.";
}

/** The questions that ask for a PDF and have none yet (a note, never a block). */
export function missingRequired(questions: { uploadRule?: UploadRule; attachment?: unknown | null }[]): number {
  return questions.filter((q) => q.uploadRule === "REQUIRED" && !q.attachment).length;
}

/**
 * Whether a child has given anything at all on one answer, for the
 * confirmations before Submit Practice and Hand In (A-041). A child who drew
 * their working on paper and attached the PDF has answered, so counting the
 * typed text alone would tell them the question was blank.
 *
 * The PDF counts on its own only where a teacher marks the answer. A reviewer
 * may put an upload box on a question the platform marks by itself, and there
 * a PDF with nothing typed really does score nothing -- saying "answered"
 * would be the comforting answer rather than the true one.
 *
 * `value` is what is typed now, with the ";" that joins an answer's boxes
 * removed: one box filled is an answer, the same test the mock paper has
 * always used.
 */
export function answerGiven(answer: { value?: string | null; attachment?: unknown | null; teacherMarked?: boolean }): boolean {
  if ((answer.value ?? "").replace(/;/g, "").trim() !== "") return true;
  return Boolean(answer.attachment) && answer.teacherMarked === true;
}

export function missingRequiredSentence(count: number): string | null {
  if (count <= 0) return null;
  return count === 1
    ? "1 question asks for a PDF and has none attached yet."
    : `${count} questions ask for a PDF and have none attached yet.`;
}
