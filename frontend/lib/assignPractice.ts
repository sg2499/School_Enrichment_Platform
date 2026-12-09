/**
 * Assign Practice: which chapters a teacher is offered, and which of their
 * sections each can go to (#263, P4-D12, 9 Dec 2026).
 *
 * The rule is the server's. Practice from a chapter is accepted only for a
 * section of the chapter's own course that the teacher holds now
 * (backend/app/api/routes_learning.py, teacher_may_currently_act_on with
 * chapter.board_course_id). A course belongs to one class, so this also
 * settles the class. The page offers exactly that: a chapter with no such
 * section isn't listed (a teacher of 5A was offered "Exponents (Class 7)",
 * seen live 23 Nov 2026), and a chosen chapter lists only its sections.
 *
 * The school calendar is still read whole (the teacher's dashboard and
 * Curriculum Map show it on purpose); only this page narrows it.
 *
 * No runtime imports, so it is unit-tested directly (scripts/run-unit-tests.mjs).
 */

/** The parts of a calendar entry this needs (types/curriculum.ts). */
export interface AssignMapping {
  boardCourseId: string;
  /** The chapter's own course, which can differ from the entry's: it is not
   *  checked when the entry is made. Absent from an older server. */
  chapterBoardCourseId?: string | null;
}

/** The parts of a teacher's current section this needs. */
export interface AssignSection {
  classLevelCode: string | null;
  boardCourseId: string;
}

/** The course whose sections a chapter's practice may go to. */
export function chapterCourseId(mapping: AssignMapping): string {
  return mapping.chapterBoardCourseId ?? mapping.boardCourseId;
}

/** The teacher's sections this chapter's practice can go to. A section
 *  whose class the platform doesn't know can't be sent anything. */
export function sectionsForChapter<S extends AssignSection>(mapping: AssignMapping | undefined, sections: S[]): S[] {
  if (!mapping) return [];
  const course = chapterCourseId(mapping);
  return sections.filter((s) => s.classLevelCode && s.boardCourseId === course);
}

/** The calendar's chapters this teacher can set practice from. */
export function assignableMappings<M extends AssignMapping>(mappings: M[], sections: AssignSection[]): M[] {
  return mappings.filter((m) => sectionsForChapter(m, sections).length > 0);
}
