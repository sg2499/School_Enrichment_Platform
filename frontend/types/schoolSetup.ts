/** School setup in one workbook, and sign-in slips (#210). */

export interface SetupProblem {
  sheet: "Teachers" | "Students";
  row: number;
  message: string;
}

export interface SetupCheck {
  ok: boolean;
  problems: SetupProblem[];
  newTeachers: number;
  teachersAlreadyHere: number;
  newStudents: number;
  studentsAlreadyHere: number;
  newSectionsTaught: number;
  sections: string[];
  /** New students whose name is already in another section (P4-D6): the
   *  admin confirms these rows before importing. Missing from an older
   *  server: none. */
  warnings?: SetupProblem[];
}

/** One new account's sign-in details, shown once. */
export interface SignInSlip {
  role: "TEACHER" | "STUDENT";
  fullName: string;
  code: string;
  initialPassword: string;
  className: string | null;
  section: string | null;
  rollNumber: string | null;
  /** A teacher's sections and subjects, e.g. "5A Mathematics". */
  teaches: string[];
}

export interface SetupImport extends SetupCheck {
  schoolName: string;
  created: SignInSlip[];
  /** New students given their section's practice still due (#291), and how
   *  many distinct sets that was. Missing from an older server: none. */
  practiceGiven?: { students: number; sets: number };
}

/** One subject of a section and the teacher who teaches it now (#276). */
export interface SectionTeacher {
  fullName: string;
  subject: string;
  assignmentId: string;
  teacherId: string;
  /** YYYY-MM-DD, an India date. */
  startDate: string;
  classLevelId: string;
  boardCourseId: string;
}

/** A subject of the section's class with no teacher now (#276). */
export interface SubjectWithoutTeacher {
  subject: string;
  classLevelId: string;
  boardCourseId: string;
  /** The previous teacher's last day, when there was one: the earliest a new one can start. */
  earliestStart: string | null;
}

export interface SectionSummary {
  className: string;
  section: string;
  students: number;
  awaitingFirstSignIn: number;
  teachers: SectionTeacher[];
  subjectsWithoutTeacher: SubjectWithoutTeacher[];
}

export interface TeacherOption {
  id: string;
  fullName: string;
  code: string | null;
}

export interface SectionsView {
  schoolName: string;
  /** False when the school has no board set: no subjects can be offered. */
  boardSet: boolean;
  sections: SectionSummary[];
  /** The school's active teachers, for the change dialog (#276). */
  teachers: TeacherOption[];
  /** For the Teachers tile (#279). */
  activeTeachers: number;
}

/** What is still waiting for marks in one class, before it changes hands. */
export interface WaitingClass {
  assignmentId: string;
  label: string;
  teacherName: string | null;
  waitingPractice: number;
  waitingPapers: number;
  /** Last school year's work still waiting in the class (NEW-P4-4). */
  withoutTeacher?: number;
}

export interface SectionSlips {
  schoolName: string;
  slips: SignInSlip[];
  alreadySignedIn: number;
}
