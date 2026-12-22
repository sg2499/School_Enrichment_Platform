"use client";

/**
 * School Setup, once Classes & Sections (#210, 29 Oct 2026; PHASE8_SCHOOL_SETUP_DESIGN.md), for
 * a school's admin: set the school up from one workbook (teachers with the
 * sections they teach, students with class, section and roll number),
 * checked whole and imported all or nothing; print the new accounts'
 * sign-in slips; see each section's students and teachers; and give a
 * section new slips for students who have not signed in yet.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, Download, FileCheck2, Upload } from "lucide-react";
import { api, describeApiError, errorMessage } from "@/lib/api";
import { IMPORT_TIMED_OUT, IMPORT_TIMEOUT_MS, IMPORT_WAIT_NOTE } from "@/lib/schoolSetupImport";
import { errorDetail } from "@/lib/errors";
import { useApiQuery } from "@/lib/hooks/useApiQuery";
import { checkSummary, practiceGivenNote } from "@/lib/schoolSetup";
import { classLabel } from "@/lib/teacherChange";
import { OwnCodeField, useOwnCode } from "@/components/security/OwnCodeField";
import { SignInSlips } from "@/components/school/SignInSlips";
import { TeacherChangeDialog, type TaughtClass, type TeacherChange } from "@/components/school/TeacherChangeDialog";
import { RosterWorkspace, type RosterReport } from "@/components/school/PeopleRoster";
import { cn } from "@/lib/utils";
import { AlertBanner, LoadError } from "@/components/ui/AlertBanner";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardBody, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { Modal } from "@/components/ui/Modal";
import { PageHeader } from "@/components/ui/PageHeader";
import { Table, TableSkeleton, TBody, TD, TH, THead, TR } from "@/components/ui/Table";
import type { SectionSlips, SectionSummary, SectionsView, SetupCheck, SetupImport, SetupProblem } from "@/types/schoolSetup";

const sectionKey = (className: string | null, section: string | null) => `${className ?? ""}|${section ?? ""}`;

/** The rows the server listed when it refused an import, as a failed check. */
function refusedCheck(err: unknown): SetupCheck | null {
  const problems = errorDetail(err, "problems");
  if (!Array.isArray(problems) || problems.length === 0) return null;
  return {
    ok: false,
    problems: problems as SetupProblem[],
    newTeachers: 0,
    teachersAlreadyHere: 0,
    newStudents: 0,
    studentsAlreadyHere: 0,
    newSectionsTaught: 0,
    sections: [],
  };
}

function SetupCard({ onImported, reissued, schoolId }: { onImported: () => void; reissued: string[]; schoolId?: string }) {
  const input = useRef<HTMLInputElement>(null);
  const importing = useRef(false);
  const [file, setFile] = useState<File | null>(null);
  const [check, setCheck] = useState<SetupCheck | null>(null);
  const [result, setResult] = useState<SetupImport | null>(null);
  const [busy, setBusy] = useState<"template" | "check" | "import" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // P4-D6: the tick that says the warned rows are different children.
  const [confirmed, setConfirmed] = useState(false);
  // R4-2: a Super Admin (here with a school chosen) gives their own code to
  // import: it issues first passwords and gives teachers their sections.
  const ownCode = useOwnCode(schoolId !== undefined);

  async function downloadTemplate() {
    setBusy("template");
    setProblem(null);
    try {
      const { data } = await api.get<Blob>("/roster/setup-template", { responseType: "blob", params: schoolId ? { schoolId } : undefined });
      const url = URL.createObjectURL(data);
      const link = document.createElement("a");
      link.href = url;
      link.download = "Krama_School_Setup.xlsx";
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setProblem(errorMessage(err, "download the template"));
    } finally {
      setBusy(null);
    }
  }

  function form(chosen: File, confirmRows?: number[], own?: string) {
    const data = new FormData();
    data.append("file", chosen);
    if (schoolId) data.append("schoolId", schoolId);
    if (confirmRows?.length) data.append("confirmRows", confirmRows.join(","));
    if (own) data.append("ownCode", own);
    return data;
  }

  async function checkFile(chosen: File) {
    setFile(chosen);
    setConfirmed(false);
    setCheck(null);
    setResult(null);
    setProblem(null);
    setBusy("check");
    try {
      const { data } = await api.post<SetupCheck>("/roster/setup/check", form(chosen));
      setCheck(data);
    } catch (err) {
      setProblem(errorMessage(err, "check this file"));
    } finally {
      setBusy(null);
      // So the same file, corrected and saved, can be chosen again.
      if (input.current) input.current.value = "";
    }
  }

  async function importFile() {
    if (!file || importing.current) return; // one press, one import
    const notReady = ownCode.check();
    if (notReady) {
      setProblem(notReady);
      return;
    }
    importing.current = true;
    setBusy("import");
    setProblem(null);
    try {
      const warned = confirmed ? (check?.warnings ?? []).map((w) => w.row) : [];
      // A large workbook can take minutes on the server; the import alone
      // waits up to ten (lib/schoolSetupImport.ts, NEW-P5-3).
      const { data } = await api.post<SetupImport>("/roster/setup/import", form(file, warned, ownCode.payload()), {
        timeout: IMPORT_TIMEOUT_MS,
      });
      setResult(data);
      setCheck(null);
      setFile(null);
      ownCode.reset();
      onImported();
    } catch (err) {
      ownCode.clear();
      // Something changed since the check (a row Krama only checks on import, or another import): list the rows.
      const refused = refusedCheck(err);
      const recheck = errorDetail(err, "warnings");
      if (refused) setCheck(refused);
      else if (Array.isArray(recheck) && recheck.length) {
        // The rows to confirm changed since the check (someone was added meanwhile): show them and ask again.
        setCheck({ ...(check as SetupCheck), warnings: recheck as SetupProblem[] });
        setConfirmed(false);
        setProblem("The students to confirm have changed since the check. Look at the list again, then tick and import.");
      } else if (describeApiError(err).kind === "timeout") setProblem(IMPORT_TIMED_OUT);
      else setProblem(errorMessage(err, "import this file"));
    } finally {
      importing.current = false;
      setBusy(null);
    }
  }

  // A section given New Slips since: its students' slips here no longer work.
  const current = result
    ? result.created.filter((s) => s.role !== "STUDENT" || !reissued.includes(sectionKey(s.className, s.section)))
    : [];
  const dropped = result ? result.created.length - current.length : 0;
  const practiceNote = result ? practiceGivenNote(result.practiceGiven) : null;
  const canImport = check !== null && check.ok && check.newTeachers + check.newStudents + check.newSectionsTaught > 0;
  const warnings = check?.ok ? check.warnings ?? [] : [];
  return (
    <Card>
      <CardHeader>
        <CardTitle>Set Up the School</CardTitle>
        <CardDescription>
          One workbook for the whole school: teachers with the sections they teach, and students with their class, section and roll number.
          It is checked first, and nothing is created until every row is right.
        </CardDescription>
      </CardHeader>
      <CardBody className="space-y-5">
        <ol className="grid gap-3 text-sm text-content-muted sm:grid-cols-3">
          <li className="rounded-2xl bg-surface-muted p-4">
            <p className="font-semibold text-content">1. Download the Template</p>
            <p className="mt-1">Fill in its Teachers and Students sheets.</p>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              className="mt-3"
              leadingIcon={<Download className="h-3.5 w-3.5" />}
              loading={busy === "template"}
              loadingLabel="Downloading"
              onClick={downloadTemplate}
            >
              Download Template
            </Button>
          </li>
          <li className="rounded-2xl bg-surface-muted p-4">
            <p className="font-semibold text-content">2. Upload It to Check</p>
            <p className="mt-1">Krama lists anything to fix, by sheet and row.</p>
            <input
              ref={input}
              id="setup-file"
              type="file"
              accept=".xlsx"
              className="sr-only"
              onChange={(e) => {
                const chosen = e.target.files?.[0];
                if (chosen) void checkFile(chosen);
              }}
            />
            <Button
              type="button"
              variant="secondary"
              size="sm"
              className="mt-3"
              leadingIcon={<Upload className="h-3.5 w-3.5" />}
              loading={busy === "check"}
              loadingLabel="Checking"
              onClick={() => input.current?.click()}
            >
              Choose Workbook
            </Button>
          </li>
          <li className="rounded-2xl bg-surface-muted p-4">
            <p className="font-semibold text-content">3. Import and Print Slips</p>
            <p className="mt-1">Each new person gets a code and first password, shown once.</p>
            <p className="mt-1">{IMPORT_WAIT_NOTE}</p>
          </li>
        </ol>

        {problem ? <AlertBanner tone="error" message={problem} /> : null}

        {check && !check.ok ? (
          <div className="space-y-3" role="alert">
            <p className="text-sm font-semibold text-coral-800">
              {check.problems.length === 1 ? "1 row to fix" : `${check.problems.length} rows to fix`} in {file?.name}. Nothing has been
              created. Correct the workbook and choose it again.
            </p>
            <Table caption="Rows to fix" minWidth="32rem">
              <THead>
                <TH>Sheet</TH>
                <TH>Row</TH>
                <TH>What to Fix</TH>
              </THead>
              <TBody>
                {check.problems.map((p, i) => (
                  <TR key={`${p.sheet}-${p.row}-${i}`}>
                    <TD>{p.sheet}</TD>
                    <TD>{p.row}</TD>
                    <TD>{p.message}</TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
        ) : null}

        {check && check.ok ? (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-line p-4">
            <p className="flex items-start gap-2 text-sm text-content">
              <FileCheck2 className="mt-0.5 h-4 w-4 shrink-0 text-jade-600" aria-hidden="true" />
              <span>
                {checkSummary(check)}
                {check.sections.length ? ` Sections: ${check.sections.join(", ")}.` : ""}
                {check.newTeachers ? " New teachers' emails and mobile numbers are checked when you import." : ""}
              </span>
            </p>
            {canImport ? (
              <Button
                type="button"
                loading={busy === "import"}
                loadingLabel="Importing"
                disabled={warnings.length > 0 && !confirmed}
                onClick={importFile}
              >
                Import
              </Button>
            ) : null}
          </div>
        ) : null}
        {check && check.ok && canImport ? (
          <OwnCodeField
            id="importOwnCode"
            ownCode={ownCode}
            issues="import gives new teachers and students first passwords, and teachers their sections"
            disabled={busy === "import"}
          />
        ) : null}

        {warnings.length ? (
          <div className="space-y-3">
            <p className="text-sm font-semibold text-saffron-900">
              {warnings.length === 1
                ? "1 new student has the same name as a student already in another section."
                : `${warnings.length} new students have the same name as students already in other sections.`}{" "}
              If one is a child who changed section, take that row out of the workbook and use Edit under Teachers &amp; Students
              instead, so their work moves with them.
            </p>
            <Table caption="Students to confirm" minWidth="32rem">
              <THead>
                <TH>Row</TH>
                <TH>What to Check</TH>
              </THead>
              <TBody>
                {warnings.map((w) => (
                  <TR key={`${w.sheet}-${w.row}`}>
                    <TD>{w.row}</TD>
                    <TD>{w.message}</TD>
                  </TR>
                ))}
              </TBody>
            </Table>
            <label className="flex items-start gap-3 rounded-2xl border border-saffron-300 bg-saffron-50 p-3 text-sm text-content">
              <input
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-brand-600"
                checked={confirmed}
                onChange={(e) => setConfirmed(e.target.checked)}
              />
              <span>
                {warnings.length === 1 ? "This is a different child." : "These are different children."} Import{" "}
                {warnings.length === 1 ? "them" : "each of them"} as a new student.
              </span>
            </label>
          </div>
        ) : null}

        {result ? (
          current.length ? (
            <SignInSlips
              slips={current}
              schoolName={result.schoolName}
              title={`Imported: ${checkSummary(result).replace(/^Ready to import: /, "")}`}
              note={`Print the slips or download the sign-in details now. These passwords are shown only here; if a slip is lost, use New Slips on its section.${
                dropped
                  ? ` ${dropped === 1 ? "1 student's slip is" : `${dropped} students' slips are`} no longer listed here: their section has new slips below.`
                  : ""
              }${practiceNote ? ` ${practiceNote}` : ""}`}
            />
          ) : result.created.length ? (
            <AlertBanner
              tone="success"
              message={`Imported. The new students' slips are in Sections below, where their section was given new slips.${
                practiceNote ? ` ${practiceNote}` : ""
              }`}
            />
          ) : (
            <AlertBanner
              tone="success"
              message={`Imported: ${result.newSectionsTaught === 1 ? "1 section was" : `${result.newSectionsTaught} sections were`} given to their teachers. No new accounts were needed.`}
            />
          )
        ) : null}
      </CardBody>
    </Card>
  );
}

function SectionsCard({
  view,
  onReload,
  onReissued,
  schoolId,
  peopleChanged = 0,
}: {
  view: ReturnType<typeof useApiQuery<SectionsView>>;
  onReload: () => void;
  onReissued: (key: string) => void;
  schoolId?: string;
  /** Goes up when someone is added, deactivated or reactivated under Teachers & Students. */
  peopleChanged?: number;
}) {
  const [asking, setAsking] = useState<SectionSummary | null>(null);
  const [busy, setBusy] = useState(false);
  // R4-2: New Slips issues new first passwords, so a Super Admin (here with
  // a school chosen) gives their own code in the dialog; its refusal shows there.
  const slipsOwnCode = useOwnCode(schoolId !== undefined);
  const [askProblem, setAskProblem] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [slips, setSlips] = useState<(SectionSlips & { label: string }) | null>(null);
  // Changing who teaches a class (#276).
  const [change, setChange] = useState<TeacherChange | null>(null);
  const [several, setSeveral] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [changed, setChanged] = useState<string | null>(null);
  useEffect(() => {
    if (peopleChanged > 0) setChanged(null);
  }, [peopleChanged]);

  function taughtClasses(section: SectionSummary): TaughtClass[] {
    return section.teachers.map((t) => ({ ...t, label: classLabel(section.className, section.section, t.subject) }));
  }

  function togglePicked(id: string) {
    setPicked((now) => {
      const next = new Set(now);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function stopSeveral() {
    setSeveral(false);
    setPicked(new Set());
  }

  function closeAsking() {
    if (busy) return;
    setAsking(null);
    setAskProblem(null);
    slipsOwnCode.reset();
  }

  async function reissue(section: SectionSummary) {
    const notReady = slipsOwnCode.check();
    if (notReady) {
      setAskProblem(notReady);
      return;
    }
    setBusy(true);
    setProblem(null);
    setAskProblem(null);
    try {
      const { data } = await api.post<SectionSlips>("/roster/sections/slips", {
        className: section.className,
        section: section.section,
        schoolId,
        ownCode: slipsOwnCode.payload(),
      });
      setSlips({ ...data, label: `${section.className}${section.section}` });
      onReissued(sectionKey(section.className, section.section));
      setAsking(null);
      slipsOwnCode.reset();
      onReload();
    } catch (err) {
      setAskProblem(errorMessage(err, "make new slips"));
      slipsOwnCode.clear();
    } finally {
      setBusy(false);
    }
  }

  if (view.problem) return <LoadError problem={view.problem} onRetry={view.reload} />;
  if (!view.data) return <TableSkeleton label="Loading the sections" rows={4} />;
  const sections = view.data.sections;
  const teachers = view.data.teachers;
  const everyTaught = sections.flatMap(taughtClasses);
  const pickedClasses = everyTaught.filter((c) => picked.has(c.assignmentId));
  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle>Sections</CardTitle>
            <CardDescription>
              Each section&apos;s students and who teaches it. Change a class&apos;s teacher from its row. Not Signed In counts students
              still on their first password.
            </CardDescription>
          </div>
          {everyTaught.length > 1 ? (
            several ? (
              <Button type="button" size="sm" variant="secondary" onClick={stopSeveral}>
                Cancel Change Several
              </Button>
            ) : (
              <Button type="button" size="sm" variant="secondary" onClick={() => { setSeveral(true); setChanged(null); }}>
                Change Several
              </Button>
            )
          ) : null}
        </div>
      </CardHeader>
      <CardBody className="space-y-4">
        {several ? (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-brand-200 bg-brand-50 p-3" role="status">
            <p className="text-sm text-content">
              {pickedClasses.length
                ? `${pickedClasses.length === 1 ? "1 class" : `${pickedClasses.length} classes`} chosen. They will all move to one teacher on one date.`
                : "Tick the classes that move to one new teacher."}
            </p>
            <Button
              type="button"
              size="sm"
              disabled={pickedClasses.length === 0}
              onClick={() => setChange({ kind: "transfer", classes: pickedClasses })}
            >
              Change Teacher
            </Button>
          </div>
        ) : null}
        {changed ? <AlertBanner tone="success" message={changed} /> : null}
        {!view.data.boardSet ? (
          <AlertBanner
            tone="info"
            message={
              schoolId !== undefined
                ? "This school has no board set, so Krama can't list its subjects to give teachers. Set its board under Schools, then come back here."
                : "Your school has no board set, so Krama can't list its subjects to give teachers. Ask your platform administrator to set it."
            }
          />
        ) : null}
        {sections.length === 0 ? (
          <EmptyState
            title="No Sections Yet"
            description="Sections appear here once the workbook above is imported."
          />
        ) : (
          <Table caption="Sections" minWidth="52rem">
            <THead>
              <TH>Section</TH>
              <TH align="right">Students</TH>
              <TH align="right">Not Signed In</TH>
              <TH>Subjects and Teachers</TH>
              <TH>
                <span className="sr-only">Actions</span>
              </TH>
            </THead>
            <TBody>
              {sections.map((s) => (
                <TR key={`${s.className}-${s.section}`}>
                  <TD className="font-semibold text-content">
                    Class {s.className} · {s.section}
                  </TD>
                  <TD align="right">{s.students}</TD>
                  <TD align="right">{s.awaitingFirstSignIn}</TD>
                  <TD>
                    <ul className="space-y-2">
                      {taughtClasses(s).map((t) => (
                        <li key={t.assignmentId} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                          {several ? (
                            <input
                              type="checkbox"
                              className="h-4 w-4 shrink-0 accent-brand-600"
                              aria-label={`Move ${t.label}`}
                              checked={picked.has(t.assignmentId)}
                              onChange={() => togglePicked(t.assignmentId)}
                            />
                          ) : null}
                          <span className="text-sm text-content">
                            <span className="font-semibold">{t.subject}</span> · {t.fullName}
                          </span>
                          {several ? null : (
                            <span className="flex flex-wrap gap-1">
                              <Button
                                type="button"
                                size="sm"
                                variant="tinted"
                                aria-label={`Change the teacher of ${t.label}`}
                                onClick={() => { setChanged(null); setChange({ kind: "transfer", classes: [t] }); }}
                              >
                                Change Teacher
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="tinted"
                                aria-label={`End ${t.label} without a successor`}
                                onClick={() => { setChanged(null); setChange({ kind: "end", taught: t }); }}
                              >
                                End Without a Successor
                              </Button>
                            </span>
                          )}
                        </li>
                      ))}
                      {s.subjectsWithoutTeacher.map((m) => {
                        const label = classLabel(s.className, s.section, m.subject);
                        return (
                          <li key={m.boardCourseId} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                            <span className="text-sm text-content">
                              <span className="font-semibold">{m.subject}</span>
                            </span>
                            <Badge tone="warning">No Teacher</Badge>
                            {several ? null : (
                              <Button
                                type="button"
                                size="sm"
                                variant="tinted"
                                aria-label={`Assign a teacher to ${label}`}
                                onClick={() => {
                                  setChanged(null);
                                  setChange({
                                    kind: "assign",
                                    subject: { label, section: s.section, classLevelId: m.classLevelId, boardCourseId: m.boardCourseId, earliestStart: m.earliestStart },
                                  });
                                }}
                              >
                                Assign Teacher
                              </Button>
                            )}
                          </li>
                        );
                      })}
                      {s.teachers.length === 0 && s.subjectsWithoutTeacher.length === 0 ? (
                        <li className="text-sm text-content-subtle">No teacher yet</li>
                      ) : null}
                    </ul>
                  </TD>
                  <TD align="right">
                    {s.awaitingFirstSignIn > 0 ? (
                      <Button type="button" size="sm" variant="tinted" onClick={() => setAsking(s)}>
                        New Slips
                      </Button>
                    ) : null}
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>
        )}
        {problem ? <AlertBanner tone="error" message={problem} /> : null}
        {slips ? (
          <SignInSlips
            slips={slips.slips}
            schoolName={slips.schoolName}
            title={`New slips for ${slips.label}: ${slips.slips.length === 1 ? "1 student" : `${slips.slips.length} students`}`}
            note={`Their earlier slips no longer work. ${
              slips.alreadySignedIn
                ? `${slips.alreadySignedIn === 1 ? "1 student has" : `${slips.alreadySignedIn} students have`} already chosen their own password and kept it. `
                : ""
            }These passwords are shown only here.`}
          />
        ) : null}
      </CardBody>
      <TeacherChangeDialog
        change={change}
        teachers={teachers}
        schoolId={schoolId}
        onClose={() => setChange(null)}
        onDone={(message) => {
          setChange(null);
          stopSeveral();
          setChanged(message);
          onReload();
        }}
        onChangedSince={() => {
          stopSeveral();
          onReload();
        }}
      />
      <Modal
        open={asking !== null}
        onClose={closeAsking}
        size="sm"
        title={asking ? `New Slips for ${asking.className}${asking.section}?` : ""}
        footer={
          <>
            <Button type="button" variant="ghost" disabled={busy} onClick={closeAsking}>
              Cancel
            </Button>
            <Button type="button" loading={busy} loadingLabel="Making Slips" onClick={() => asking && void reissue(asking)}>
              Make New Slips
            </Button>
          </>
        }
      >
        {asking ? (
          <div className="space-y-4">
            <p className="text-sm text-content-muted">
              The {asking.awaitingFirstSignIn === 1 ? "student" : `${asking.awaitingFirstSignIn} students`} in Class {asking.className} ·{" "}
              {asking.section} who {asking.awaitingFirstSignIn === 1 ? "has" : "have"} not signed in yet will get a new first password, and
              their earlier slips will stop working. Students who have chosen their own password are not changed.
            </p>
            <OwnCodeField
              id="slipsOwnCode"
              ownCode={slipsOwnCode}
              issues="gives new first passwords"
              disabled={busy}
              invalid={Boolean(askProblem)}
              describedBy={askProblem ? "slipsProblem" : undefined}
            />
            {askProblem ? (
              <p id="slipsProblem" role="alert" className="flex items-start gap-2 text-[0.8125rem] font-medium text-coral-700">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                {askProblem}
              </p>
            ) : null}
          </div>
        ) : null}
      </Modal>
    </Card>
  );
}

type SetupTab = "setup" | "people";

/**
 * School Setup (#242): the one place a school is set up and kept up to date.
 * Set Up: the workbook (teachers with their sections, students with class,
 * section and roll number) and each section's slips. Teachers & Students:
 * everyone's accounts, adding one late joiner, new passwords, deactivating.
 * A school's admin sees their own school; the Super Admin passes the school
 * they chose (#211), with its picker.
 */
export function SchoolSetup({ schoolId, picker }: { schoolId?: string; picker?: React.ReactNode } = {}) {
  const view = useApiQuery<SectionsView>("/roster/sections", { schoolId }, { action: "load the school's sections" });
  const [reissued, setReissued] = useState<string[]>([]);
  const [tab, setTab] = useState<SetupTab>("setup");
  // An import adds people: the Teachers & Students list reloads too, so it
  // never shows the school as it was before the import (NEW-P4B2-7).
  const [rosterSignal, setRosterSignal] = useState(0);
  // A change under Teachers & Students (a teacher added, deactivated or
  // reactivated) reloads the sections, so the tiles, the table and the
  // change dialog's teacher list never go stale (#279).
  const reload = useRef(view.reload);
  useEffect(() => {
    reload.current = view.reload;
  }, [view.reload]);
  const lastPeople = useRef<RosterReport["people"]>(null);
  // Raised with each such change, so the Sections card drops a sentence
  // the change may have made untrue ("… now teaches 5Z" after that teacher
  // is deactivated: Phase 6 F4, #8). The first load raises nothing.
  const [peopleChanged, setPeopleChanged] = useState(0);
  const handleReport = useCallback((next: RosterReport) => {
    if (next.people && lastPeople.current && next.people !== lastPeople.current) {
      reload.current();
      setPeopleChanged((n) => n + 1);
    }
    if (next.people) lastPeople.current = next.people;
  }, []);
  const sections = view.data?.sections ?? [];
  const students = sections.reduce((n, s) => n + s.students, 0);
  const waiting = sections.reduce((n, s) => n + s.awaitingFirstSignIn, 0);
  const isPlatformAdmin = schoolId !== undefined;
  const teachers = view.problem ? "—" : view.data ? view.data.activeTeachers : null;
  return (
    <div className="space-y-6">
      <PageHeader
        surface="masthead"
        eyebrow="School"
        title="School Setup"
        description="Set up the whole school here: teachers with the sections they teach, students with their class and section, sign-in slips, and every account afterwards."
        stats={[
          { label: "Teachers", value: teachers },
          { label: "Sections", value: view.problem ? "—" : view.data ? sections.length : null },
          { label: "Students", value: view.problem ? "—" : view.data ? students : null },
          {
            label: "Not Signed In",
            value: view.problem ? "—" : view.data ? waiting : null,
            tone: waiting ? "attention" : undefined,
            hint: "Still on their first password",
          },
        ]}
      >
        {picker}
      </PageHeader>
      <div role="group" aria-label="School setup sections" className="flex flex-wrap items-center gap-2">
        {([
          ["setup", "Onboarding"],
          ["people", "Teachers & Students"],
        ] as const).map(([key, label]) => {
          const pressed = tab === key;
          return (
            <button
              key={key}
              type="button"
              aria-pressed={pressed}
              onClick={() => {
                setTab(key);
                if (key === "setup") view.reload();
              }}
              className={cn(
                "flex h-11 items-center rounded-2xl px-4 text-[0.875rem] font-semibold transition duration-200 ease-spring",
                pressed
                  ? "bg-brand-gradient text-content-inverse shadow-brand"
                  : "border border-line-strong bg-surface text-content-muted hover:border-brand-300 hover:text-content",
              )}
            >
              {label}
            </button>
          );
        })}
      </div>
      {/* Both stay mounted, so the roster is loaded once and keeps its place when the tab changes. */}
      <div className={cn("space-y-6", tab !== "setup" && "hidden")}>
        <SetupCard
          schoolId={schoolId}
          onImported={() => {
            setReissued([]);
            view.reload();
            setRosterSignal((n) => n + 1);
          }}
          reissued={reissued}
        />
        <SectionsCard
          schoolId={schoolId}
          view={view}
          onReload={view.reload}
          onReissued={(key) => setReissued((keys) => [...keys, key])}
          peopleChanged={peopleChanged}
        />
      </div>
      <div className={cn(tab !== "people" && "hidden")}>
        <RosterWorkspace
          isPlatformAdmin={isPlatformAdmin}
          schoolId={schoolId ?? ""}
          onReport={handleReport}
          reloadSignal={rosterSignal}
        />
      </div>
    </div>
  );
}
