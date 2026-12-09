// Mirrors backend/app/api/routes_curriculum_admin.py's response shapes.

export type ChapterStatus = "DRAFT" | "REVIEW" | "PUBLISHED" | "ARCHIVED";
export type ConceptLessonStatus = "DRAFT" | "REVIEW" | "PUBLISHED" | "ARCHIVED";
export type QuestionStatus = "DRAFT" | "SME_REVIEW" | "APPROVED" | "PUBLISHED";

// The free automated content-quality check (question_quality_service.py),
// separate from QuestionStatus above -- this is "does the content look
// right", not "where is it in the review workflow". FLAGGED always needs a
// human; VERIFIED means a computed check confirmed the stored answer is
// correct; UNVERIFIED means nothing could check it either way, and is
// deliberately never treated the same as VERIFIED.
export type QualityStatus = "UNCHECKED" | "FLAGGED" | "VERIFIED" | "UNVERIFIED";

export type ChapterSummary = {
  id: string;
  code: string;
  chapterNo: number;
  title: string;
  status: ChapterStatus;
  disciplineId: string;
  // A chapter's real identity is (boardCourseId, disciplineId,
  // curriculumVersionId, code) -- not just disciplineId+code -- so the same
  // human-facing code can safely coexist across different classes and
  // syllabus editions (18 Aug 2026, see backend Chapter model docstring).
  boardCourseId: string;
  /** Which board and class the chapter is in (#244). */
  boardCode?: string | null;
  /** What people read for the board: "ICSE", never "CISCE" (P4-D9). */
  boardName?: string | null;
  classLevelCode?: string | null;
  curriculumVersionId: string;
  termId: string | null;
  sequence: number;
  conceptLessonCount: number;
  questionCount: number;
  createdAt: string | null;
  updatedAt: string | null;
  /** Super Admin only (#212): how far the chapter's questions are through review. */
  approvedQuestionCount?: number;
  flaggedQuestionCount?: number;
  publishedLessonCount?: number;
  /** Practice sets still in draft: a published chapter with some is not finished (Approve and Publish completes it). */
  draftActivityCount?: number;
};

// "DRAFT" | "REVIEW" | "PUBLISHED" | "ARCHIVED" -- same lifecycle shape as
// ChapterStatus/ConceptLessonStatus. A school ADMIN only ever sees chapters
// belonging to a PUBLISHED curriculum version (enforced server-side).
export type CurriculumVersionStatus = "DRAFT" | "REVIEW" | "PUBLISHED" | "ARCHIVED";

export type CurriculumVersion = {
  id: string;
  boardId: string;
  code: string;
  label: string;
  status: CurriculumVersionStatus;
  effectiveFrom: string | null;
  effectiveTo: string | null;
  createdAt: string | null;
  updatedAt: string | null;
};

export type ConceptLessonSummary = {
  id: string;
  code: string;
  title: string;
  status: ConceptLessonStatus;
  sequence: number;
  questionCount: number;
  /** Super Admin only (#212): its questions approved or published, in review, and flagged so far. */
  review?: { approved: number; inReview: number; flagged: number };
};

export type ChapterDetail = ChapterSummary & {
  conceptLessons: ConceptLessonSummary[];
};

// Full content for one question -- the actual review surface (stem, every
// option, correct answer, explanation), not just a status badge. Mirrors
// GET /curriculum-admin/concept-lessons/{id}/questions.
export type QuestionDetail = {
  id: string;
  code: string;
  conceptLessonId: string;
  questionType: string;
  difficulty: number | null;
  competency: string | null;
  stem: string;
  figureSvg?: string | null;
  optionA: string | null;
  optionB: string | null;
  optionC: string | null;
  optionD: string | null;
  correctAnswer: string;
  acceptedVariants: string | null;
  hint: string | null;
  explanation: string | null;
  misconceptionTag: string | null;
  marks: number;
  timeSeconds: number | null;
  autoGradable: boolean;
  shuffleOptions: boolean;
  responseFormat: string | null;
  mediaRequired: string | null;
  teacherNote: string | null;
  status: QuestionStatus;
  /** #234: the question this one repeats (kept in the bank, left out of
   *  practice sets and bulk approval). Absent or null: not a repeat. */
  repeatOfId?: string | null;
  qualityStatus: QualityStatus;
  qualityFlags: string[];
  // How a measured answer is marked (Phase 4, #164). Optional: an older
  // server does not send them, and the card then shows nothing about it.
  answerUnit?: string | null;
  answerUnitLabel?: string | null;
  /** The unit marking uses: the recorded one, or (13 Oct 2026) one read
   *  from the question's wording when none is recorded. */
  effectiveAnswerUnit?: string | null;
  effectiveAnswerUnitLabel?: string | null;
  answerUnitSource?: "RECORDED" | "QUESTION" | null;
  /** What is stored; null means "not set" (the Response Format decides). */
  unitRule?: UnitRule | null;
  /** What marking follows, after that default. */
  effectiveUnitRule?: UnitRule;
  /** PDF upload (#237): the reviewer's setting (null = the platform decides), what applies, and why. */
  uploadRule?: "REQUIRED" | "OPTIONAL" | "NONE" | null;
  effectiveUploadRule?: "REQUIRED" | "OPTIONAL" | "NONE";
  uploadRuleReason?: string | null;
  allowUnitConversion?: boolean;
  numericTolerance?: string | null;
  decimalPlaces?: number | null;
  unitMark?: number | null;
  /** Advice for the reviewer, never a quality flag. */
  markingNotes?: string[];
};

export type UnitRule = "NONE" | "STATED" | "REQUIRED";

/** One unit an Answer Unit can be (GET /curriculum-admin/marking-units). */
export type MarkingUnit = { code: string; kind: string; label: string; singular: string };

export type BulkApproveResult = {
  approvedCount: number;
  /** Sent back for rework by a person, so a batch leaves it alone (A-012). */
  skippedSentBackCount: number;
  skippedFlaggedCount: number;
  skippedUnverifiedCount: number;
  skippedAlreadyDoneCount: number;
};

export type ApproveAndPublishResult = BulkApproveResult & {
  publishedChapters: string[];
  alreadyPublishedChapters: string[];
  heldChapters: { code: string; title: string; reason: string }[];
  lessonsPublished: number;
  activitiesPublished: number;
};

export type BoardCourseOption = {
  id: string;
  code: string;
  displayName: string;
  boardId: string;
  boardCode: string;
  /** What people read for the board (P4-D9). */
  boardName: string;
  classLevelId: string;
  classLevelCode: string;
  classLevelDisplayName: string;
};

// Board -> Class -> Subject cascading filter lookups (19 Aug 2026), backing
// GET /curriculum-admin/boards and GET /curriculum-admin/disciplines.
export type BoardOption = {
  id: string;
  code: string;
  name: string;
};

export type DisciplineOption = {
  id: string;
  code: string;
  displayName: string;
  subjectGroupId: string;
};

export type SchoolOption = {
  id: string;
  name: string;
  /** The stored code (CISCE, CBSE). Print boardName, never this. */
  board: string | null;
  /** What people read for the board: "ICSE" for CISCE (P4-D9). */
  boardName?: string | null;
  /** The boards the school's calendar takes chapters from; null when it
   *  has no board saved (any board). */
  boardIds?: string[] | null;
  city: string | null;
  /** Present when the list was asked for suspended schools too (#211). */
  isActive?: boolean;
};

// section was dropped 19 Aug 2026 -- "n number of sections for a class in a
// school ... all will follow the same syllabus no matter what" (Shailesh).
// A mapping is one schedule per class; see migration d8a3f6c1b2e7.
export type SchoolCurriculumMapEntry = {
  id: string;
  schoolId: string;
  boardCourseId: string;
  chapterId: string;
  // Added 20 Aug 2026 for Phase 3's teacher Assign workspace -- null on any
  // response that doesn't enrich them (see routes_curriculum_admin.py's
  // _map_summary), so a TEACHER's read-only list can show the chapter's
  // title/status without a second lookup per row.
  chapterTitle?: string | null;
  chapterCode?: string | null;
  chapterStatus?: string | null;
  /** The chapter's own course (#263): Assign Practice offers the chapter
   *  only for sections of it. Absent from an older server. */
  chapterBoardCourseId?: string | null;
  className: string | null;
  teacherId: string | null;
  plannedStartDate: string | null;
  plannedEndDate: string | null;
  textbookReference: string | null;
  sequence: number;
};

/** GET /curriculum-admin/chapters/{id}/repeats (#234). */
export type ChapterRepeat = {
  id: string;
  code: string;
  stem: string;
  correctAnswer: string;
  status: QuestionStatus;
  keptId: string;
  keptCode: string | null;
};
export type ChapterRepeats = { chapterId: string; chapterTitle: string; count: number; repeats: ChapterRepeat[] };
