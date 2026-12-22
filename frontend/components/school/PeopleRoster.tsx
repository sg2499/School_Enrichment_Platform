"use client";

/** Account roster (#242): part of School Setup (components/school/SchoolSetup.tsx), which replaced the People nav item that was
 * a soon:true stub until 19 Aug 2026 (Shailesh: "the super admin would need
 * to create the admin accounts and then the admin would have to create the
 * teacher and student accounts respectively ... that is an integral part of
 * the platform from where the super admin, admin and teacher can keep track
 * of the respective data under them"). Backend: routes_roster.py.
 *
 * Second pass (19 Aug 2026, same day): the first version packed Roster and
 * Add People into two cramped side-by-side cards, which reads fine with two
 * test accounts and falls apart the moment a real school has hundreds of
 * students. Redesigned around the shape of the actual data: role (Admin /
 * Teacher / Student) is the primary dimension -- each has its own columns,
 * its own code scheme, its own create form -- so it's the top-level tab.
 * Roster vs. Add People is the secondary dimension underneath it. Both tabs
 * get the full page width; the roster is a real table with search, a
 * status filter, and client-side pagination so a few thousand rows in one
 * school renders as a scrollable page, not a DOM of thousands of <li>s.
 *
 * Shared between ADMIN and SUPER_ADMIN, same pattern as /admin/curriculum:
 * a school's own ADMIN acts on their school implicitly; SUPER_ADMIN picks
 * a school first (reusing the same /curriculum-admin/schools lookup
 * Curriculum Studio already built). ADMIN never sees the Admin tab at all
 * -- per Shailesh's own framing, admins manage teachers/students, only a
 * Super Admin manages admins.
 *
 * Phase 2a pass (30 Sep 2026): same structure, finished. Every toggle now
 * exposes its pressed state to assistive tech (they were plain buttons
 * whose only "selected" signal was colour); the roster loads as skeleton
 * rows rather than a line of text; the status filter carries live counts,
 * which is where the already-computed-but-never-shown active totals went;
 * a deactivate/reactivate click shows its own progress and can't be
 * double-fired; and a bulk import now refreshes the roster behind it (it
 * used to leave the tab counts and table stale until a manual refresh).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  KeyRound,
  LockOpen,
  Pencil,
  RefreshCw,
  Search,
  ShieldOff,
  UserPlus,
  Users,
  UserX,
  X,
} from "lucide-react";
import { Card } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Modal } from "@/components/ui/Modal";
import { Table } from "@/components/ui/Table";
import { TextField } from "@/components/ui/Field";
import { RosterIllustration } from "@/components/brand/Graphics";
import { OwnCodeField, useOwnCode } from "@/components/security/OwnCodeField";
import { api, errorMessage } from "@/lib/api";
import { describeError, errorDetail } from "@/lib/errors";
import { endClassesCopy, HOLDS_SECTIONS_CODE, readHeldSections, type HeldSection } from "@/lib/teacherSections";
import {
  contactChanged,
  contactOutcome,
  deactivateQuestion,
  moveOutcome,
  placeOf,
  statusOutcome,
  unlockOutcome,
  type EditResult,
} from "@/lib/personEdit";
import { practiceAddedNote } from "@/lib/schoolSetup";
import { EditPersonDialog } from "@/components/school/EditPersonDialog";
import { ResetTwoFactorDialog } from "@/components/school/ResetTwoFactorDialog";
import { RESET_PASSWORD_LEAVES_TWO_FACTOR } from "@/lib/twoFactorCopy";
import { AlertBanner } from "@/components/ui/AlertBanner";
import { cn, initialsFromName } from "@/lib/utils";

type PersonRole = "ADMIN" | "TEACHER" | "STUDENT";
type Mode = "roster" | "add";
type StatusFilter = "all" | "active" | "inactive";

interface Person {
  id: string;
  role: PersonRole;
  fullName: string;
  email: string | null;
  code: string | null;
  schoolId: string;
  schoolName: string | null;
  className?: string | null;
  section?: string | null;
  designation?: string | null;
  isActive: boolean;
  /** Five wrong passwords in a row, and the lock is still running (A-021).
   *  Missing from a server that predates it: read as not locked. */
  isLocked?: boolean;
  /** The roll number in their section, for a student (#210). */
  rollNumber?: string | null;
  /** Never signed in: their code can still be changed (NEW-P3-5). */
  neverSignedIn?: boolean;
  /** A School Admin with two-factor on: only then is there one to reset (NEW-P3-1). */
  twoFactor?: boolean;
  /** A teacher's mobile, which signs them in; corrected in Edit Teacher (#290). */
  mobile?: string | null;
}

interface CreatedPerson extends Person {
  initialPassword: string;
  /** A new student's section's practice still due, added to their list (#291). */
  practiceAdded?: number;
}

/** What POST /roster/people/{id}/reset-password answers with. The password
 *  is in this response and nowhere else (routes_roster.py stores a hash). */
interface PasswordReset {
  id: string;
  fullName: string;
  role: PersonRole;
  signInWith: string | null;
  temporaryPassword: string;
}

/** Credentials on screen for their one and only showing: a new account's,
 *  or the temporary password from a reset. */
type Handover =
  | { kind: "created"; person: CreatedPerson }
  | { kind: "reset"; reset: PasswordReset }
  // A code changed before first sign-in (NEW-P3-5): a new code and a new
  // first password, shown once, like a reset.
  | { kind: "code"; reset: PasswordReset }
  // A School Admin's two-factor reset by a Super Admin (NEW-P3-1): it comes
  // with a temporary password, shown once, like a reset.
  | { kind: "twoFactor"; reset: PasswordReset };

/**
 * What a person is told to sign in with (3 Oct 2026).
 *
 * A teacher or a student is always issued a code, and may also have an
 * email; either signs them in. This page used to hand over the email when
 * there was one (the roster column, the new-account callout, the bulk
 * credentials file) while a password reset handed over the code -- so the
 * same person was given two different "logins" depending on which button
 * the admin pressed. The code is the one every teacher and student has, the
 * one the reset returns, and the one the sign-in page asks for first, so it
 * is what is handed over everywhere. Admins have no code: theirs is the
 * email.
 */
function loginIdFor(role: PersonRole, code: string | null | undefined, email: string | null | undefined): string {
  return (role === "ADMIN" ? email : code || email) || "";
}

/**
 * What that login is called, per role -- the words the sign-in page itself
 * uses ("Student Code or Email", "Teacher Code or Email", "Admin Email"),
 * so what an admin hands over is named the way the person will be asked
 * for it. Given the value too: a teacher or student with no code (none
 * exist, but the type allows it) is handed their email, and that is an
 * email whatever their role.
 */
const LOGIN_LABEL: Record<PersonRole, string> = { ADMIN: "Email", TEACHER: "Teacher Code", STUDENT: "Student Code" };
function loginLabelFor(role: PersonRole, loginId?: string | null): string {
  return loginId && loginId.includes("@") ? "Email" : LOGIN_LABEL[role];
}

function handoverName(handover: Handover): string {
  return handover.kind === "created" ? handover.person.fullName : handover.reset.fullName;
}

/**
 * What the person does with a password someone else issued, in the order
 * it really happens for them (backend/app/dependencies.py checks the
 * password before two-factor; an enrolled admin gives their code at
 * sign-in, before either).
 */
function whatHappensNext(role: PersonRole, kind: Handover["kind"]): string {
  if (kind === "code") return "Give them these details on a new slip. They choose their own password when they sign in.";
  if (kind === "twoFactor")
    return "Give it only to them, through a phone number or email you already have on record. At their next sign-in they choose their own password, then set up two-factor again.";
  if (role !== "ADMIN") return "It is temporary: they choose their own password when they sign in.";
  return kind === "created"
    ? "It is temporary: at their first sign-in they choose their own password, then set up two-factor."
    : // True whether or not they have set up two-factor yet: the password
      // is asked for first either way, and a reset leaves two-factor as it was.
      "It is temporary: they choose their own password as soon as they sign in. Their two-factor setup is unchanged.";
}

// "School Admin", not "Admin": the name the rail, the footer and the tab
// title use for the role (lib/pageTitle.ts), and the one that cannot be
// mistaken for the Super Admin creating the account.
const ROLE_LABEL: Record<PersonRole, string> = { ADMIN: "School Admins", TEACHER: "Teachers", STUDENT: "Students" };
const ROLE_LABEL_SINGULAR: Record<PersonRole, string> = { ADMIN: "School Admin", TEACHER: "Teacher", STUDENT: "Student" };
const STATUS_FILTER_LABEL: Record<StatusFilter, string> = { all: "All", active: "Active", inactive: "Inactive" };
const PAGE_SIZE = 25;

/** Shared look for the small segmented toggles on this page (role tabs sit
 *  one level up and have their own, heavier treatment). Pressed state is
 *  ink-900 with white text, 17:1; resting is content-muted on white, 8.7:1. */
function segmentClass(pressed: boolean) {
  return cn(
    "inline-flex h-9 items-center gap-1.5 rounded-full px-4 text-[0.8125rem] font-semibold transition duration-200 ease-spring",
    pressed ? "bg-ink-900 text-white shadow-xs" : "text-content-muted hover:bg-surface-muted hover:text-content",
  );
}

/** What the roster under the masthead has loaded, reported upward so the
 *  masthead's figures are the same rows the table shows -- one read, not
 *  two that can disagree. `people` is null until the first load lands. */
export type RosterReport = { people: Person[] | null; failed: boolean };

export const NO_REPORT: RosterReport = { people: null, failed: false };

export function RosterWorkspace({
  isPlatformAdmin,
  schoolId,
  schoolLabel,
  onReport,
  reloadSignal = 0,
}: {
  isPlatformAdmin: boolean;
  schoolId: string;
  schoolLabel?: string;
  /** Told what has loaded, for the masthead's figures. */
  onReport: (report: RosterReport) => void;
  /** Raised by the page when people were added elsewhere on it (a workbook
   *  import on Onboarding), so this list shows them without a Refresh
   *  (NEW-P4B2-7, seen live 8 Dec 2026). */
  reloadSignal?: number;
}) {
  const availableRoles = useMemo<PersonRole[]>(
    () => (isPlatformAdmin ? ["ADMIN", "TEACHER", "STUDENT"] : ["TEACHER", "STUDENT"]),
    [isPlatformAdmin],
  );
  const [activeRole, setActiveRole] = useState<PersonRole>(availableRoles[0]);
  const [mode, setMode] = useState<Mode>("roster");
  useEffect(() => {
    if (activeRole !== "ADMIN") setMode("roster");
  }, [activeRole]);
  const [people, setPeople] = useState<Person[]>([]);
  const [loading, setLoading] = useState(true);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  // One hand-over on screen at a time: showing a second set of credentials
  // under the first is how the wrong password gets read out to someone.
  const [handover, setHandover] = useState<Handover | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  // Resetting a password is asked about before it is done: it signs the
  // person out everywhere and kills the password they have, on one click.
  const [resetTarget, setResetTarget] = useState<Person | null>(null);
  // R4-2: a Super Admin gives their own code to issue a password.
  const resetOwnCode = useOwnCode(isPlatformAdmin);
  // Reset Two-Factor (NEW-P3-1): a Super Admin, for a School Admin.
  const [twoFactorTarget, setTwoFactorTarget] = useState<Person | null>(null);
  // #273: a teacher who still teaches is deactivated only after the admin
  // has seen which classes end with them.
  const [endTarget, setEndTarget] = useState<{ person: Person; sections: HeldSection[] } | null>(null);
  const [ending, setEnding] = useState(false);
  const [endError, setEndError] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<string | null>(null);
  // Correcting a person (A-039): the row being edited, and what the last
  // save did, said once above the roster.
  const [editTarget, setEditTarget] = useState<Person | null>(null);
  // The page's one outcome sentence (Phase 6 F4, #8): each new action
  // replaces it, so an earlier "Saved…" never sits beside a later reset.
  const [savedNote, setSavedNote] = useState<string | null>(null);
  // Deactivate asks first, for every role (#13). A teacher who still teaches
  // a class is then asked about the classes (the server says so), one dialog
  // after the other.
  const [deactivateTarget, setDeactivateTarget] = useState<Person | null>(null);

  const loadPeople = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const { data } = await api.get<{ people: Person[] }>("/roster/people", {
        params: { schoolId: isPlatformAdmin ? schoolId : undefined, includeInactive: true },
      });
      setPeople(data.people);
      setHasLoaded(true);
    } catch (err) {
      setLoadError(errorMessage(err, "load this list of people"));
    } finally {
      setLoading(false);
    }
  }, [isPlatformAdmin, schoolId]);

  useEffect(() => {
    loadPeople();
  }, [loadPeople]);

  useEffect(() => {
    if (reloadSignal > 0) void loadPeople();
    // Only a new signal reloads; loadPeople's own changes are handled above.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadSignal]);

  // The masthead counts what this table holds. Reported after every load,
  // so creating, importing, deactivating or reactivating someone moves the
  // figures as it moves the rows.
  useEffect(() => {
    onReport({ people: hasLoaded ? people : null, failed: !hasLoaded && Boolean(loadError) });
  }, [onReport, people, hasLoaded, loadError]);

  const roleCounts = useMemo(() => {
    const counts: Record<PersonRole, { total: number; active: number }> = {
      ADMIN: { total: 0, active: 0 },
      TEACHER: { total: 0, active: 0 },
      STUDENT: { total: 0, active: 0 },
    };
    for (const person of people) {
      counts[person.role].total += 1;
      if (person.isActive) counts[person.role].active += 1;
    }
    return counts;
  }, [people]);

  function handleStatusToggle(person: Person) {
    if (togglingId) return;
    if (person.isActive) {
      setDeactivateTarget(person);
      return;
    }
    void changeStatus(person);
  }

  async function changeStatus(person: Person) {
    // One row at a time: the button shows its own progress, and a second
    // click while the first is in flight would otherwise toggle it straight
    // back again.
    if (togglingId) return;
    setTogglingId(person.id);
    setDeactivateTarget(null);
    setSavedNote(null);
    try {
      await api.patch(`/roster/people/${person.id}/status`, { isActive: !person.isActive });
      setSavedNote(statusOutcome(person.fullName, !person.isActive));
      await loadPeople();
    } catch (err) {
      const sections = describeError(err).code === HOLDS_SECTIONS_CODE ? readHeldSections(errorDetail(err, "sections")) : null;
      if (sections) {
        setEndError(null);
        setEndTarget({ person, sections });
      } else {
        setLoadError(errorMessage(err, `${person.isActive ? "deactivate" : "reactivate"} ${person.fullName}`));
      }
    } finally {
      setTogglingId(null);
    }
  }

  async function handleEndClassesAndDeactivate() {
    if (!endTarget || ending) return;
    const { person, sections } = endTarget;
    setEnding(true);
    setEndError(null);
    setSavedNote(null);
    try {
      await api.patch(`/roster/people/${person.id}/status`, {
        isActive: false,
        endSections: sections.map((s) => s.id),
      });
      setEndTarget(null);
      setSavedNote(statusOutcome(person.fullName, false));
      await loadPeople();
    } catch (err) {
      // The classes changed since the dialog opened (one added or ended by
      // someone else): show the new list and ask again, rather than end a
      // class the admin never saw.
      const fresh = describeError(err).code === HOLDS_SECTIONS_CODE ? readHeldSections(errorDetail(err, "sections")) : null;
      if (fresh) {
        setEndTarget({ person, sections: fresh });
        setEndError("The classes this teacher teaches have changed. Check the list again before you confirm.");
      } else {
        setEndError(errorMessage(err, `deactivate ${person.fullName}`));
      }
    } finally {
      setEnding(false);
    }
  }

  function closeEndDialog() {
    if (ending) return;
    setEndTarget(null);
    setEndError(null);
  }

  const endCopy = endTarget ? endClassesCopy(endTarget.person.fullName, endTarget.sections) : null;

  // Opens a locked sign-in before its few minutes are up (A-021). Changes
  // nothing else -- not the password, not the sessions -- so it needs no
  // question first, unlike Reset Password.
  async function handleUnlock(person: Person) {
    if (togglingId) return;
    setTogglingId(person.id);
    setSavedNote(null);
    try {
      await api.post(`/roster/people/${person.id}/unlock`);
      setSavedNote(unlockOutcome(person.fullName));
      await loadPeople();
    } catch (err) {
      setLoadError(errorMessage(err, `unlock ${person.fullName}'s sign-in`));
    } finally {
      setTogglingId(null);
    }
  }

  async function handleResetPassword() {
    if (!resetTarget || resetting) return;
    const notReady = resetOwnCode.check();
    if (notReady) {
      setResetError(notReady);
      return;
    }
    setResetting(true);
    setResetError(null);
    try {
      const ownCode = resetOwnCode.payload();
      const { data } = await api.post<PasswordReset>(
        `/roster/people/${resetTarget.id}/reset-password`,
        ownCode === undefined ? undefined : { ownCode },
      );
      setHandover({ kind: "reset", reset: data });
      setSavedNote(null);
      setResetTarget(null);
      resetOwnCode.reset();
    } catch (err) {
      setResetError(errorMessage(err, `reset ${resetTarget.fullName}'s password`));
      resetOwnCode.clear();
    } finally {
      setResetting(false);
    }
  }

  function closeResetDialog() {
    if (resetting) return;
    setResetTarget(null);
    setResetError(null);
    resetOwnCode.reset();
  }

  function handleEdited(result: EditResult, name: string) {
    const target = editTarget;
    setEditTarget(null);
    if (target && result.signIn) {
      setHandover({
        kind: "code",
        reset: {
          id: target.id,
          fullName: name,
          role: target.role,
          signInWith: result.signIn.signInWith,
          temporaryPassword: result.signIn.temporaryPassword,
        },
      });
    }
    // The new sign-in details say enough on their own when only the code changed.
    setSavedNote(
      result.moved
        ? moveOutcome(name, result.moved)
        : result.signIn
          ? null
          : contactChanged(result) && result.person
            ? contactOutcome(name, result.person)
            : result.changed.length
              ? `Saved ${name}'s details.`
              : null,
    );
    void loadPeople();
  }

  return (
    <div className="space-y-5">
      {handover ? (
        <HandoverCallout
          handover={handover}
          onDismiss={() => setHandover(null)}
          onViewRoster={
            handover.kind === "created"
              ? () => {
                  setActiveRole(handover.person.role);
                  setMode("roster");
                  setHandover(null);
                }
              : undefined
          }
        />
      ) : null}

      {savedNote ? (
        <AlertBanner
          tone="success"
          message={savedNote}
          action={
            <Button type="button" variant="ghost" size="sm" onClick={() => setSavedNote(null)}>
              Dismiss
            </Button>
          }
        />
      ) : null}

      <EditPersonDialog
        person={editTarget}
        personId={editTarget?.id ?? null}
        onClose={() => setEditTarget(null)}
        onSaved={handleEdited}
        isSuperAdmin={isPlatformAdmin}
      />

      <ResetTwoFactorDialog
        target={twoFactorTarget}
        onClose={() => setTwoFactorTarget(null)}
        onReset={(result) => {
          setTwoFactorTarget(null);
          setHandover({ kind: "twoFactor", reset: result });
          setSavedNote(null);
          void loadPeople();
        }}
      />

      <Modal
        open={Boolean(resetTarget)}
        onClose={closeResetDialog}
        size="sm"
        eyebrow="Reset Password"
        title={resetTarget ? resetTarget.fullName : ""}
        footer={
          // Pushed to the trailing edge, the committed action last: where a
          // confirmation's buttons are looked for.
          <div className="ml-auto flex flex-wrap items-center gap-3">
            <Button type="button" variant="ghost" onClick={closeResetDialog} disabled={resetting}>
              Cancel
            </Button>
            <Button
              type="button"
              onClick={handleResetPassword}
              loading={resetting}
              loadingLabel="Resetting"
              leadingIcon={<KeyRound className="h-4 w-4" />}
            >
              Reset Password
            </Button>
          </div>
        }
      >
        {resetTarget ? (
          <div className="space-y-4">
            <p className="text-[0.9375rem] leading-relaxed text-content text-pretty">
              This gives {resetTarget.fullName} a new temporary password, shown to you once at the top of this page.
            </p>
            <ul className="space-y-2 text-[0.875rem] leading-relaxed text-content-muted">
              <li className="flex items-start gap-2.5">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-jade-600" aria-hidden />
                Their current password stops working straight away.
              </li>
              <li className="flex items-start gap-2.5">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-jade-600" aria-hidden />
                They are signed out on every device.
              </li>
              <li className="flex items-start gap-2.5">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-jade-600" aria-hidden />
                {resetTarget.role === "ADMIN"
                  ? RESET_PASSWORD_LEAVES_TWO_FACTOR
                  : "They choose their own password the next time they sign in."}
              </li>
            </ul>
            {/* The page shows one set of credentials at a time, and they are
                shown once. Without this, resetting a second person silently
                took the first one's password off the screen -- leaving them
                signed out with a password nobody had written down.
                saffron-900 on saffron-50: 9.3:1. */}
            {handover ? (
              <p className="flex items-start gap-2.5 rounded-2xl border border-saffron-200 bg-saffron-50 p-3 text-[0.8125rem] font-medium leading-relaxed text-saffron-900">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                <span>
                  {handoverName(handover)}&rsquo;s password is still showing on this page, and this will replace it.
                  Copy it or note it down first.
                </span>
              </p>
            ) : null}
            <OwnCodeField
              id="resetPasswordOwnCode"
              ownCode={resetOwnCode}
              issues="gives a new password"
              disabled={resetting}
              invalid={Boolean(resetError)}
              describedBy={resetError ? "resetPasswordProblem" : undefined}
            />
            {resetError ? (
              <p id="resetPasswordProblem" role="alert" className="flex items-start gap-2 text-[0.8125rem] font-medium text-coral-700">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                {resetError}
              </p>
            ) : null}
          </div>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(deactivateTarget)}
        onClose={() => setDeactivateTarget(null)}
        size="sm"
        eyebrow={deactivateTarget ? deactivateQuestion(deactivateTarget.role).eyebrow : ""}
        title={deactivateTarget ? `Deactivate ${deactivateTarget.fullName}?` : ""}
        footer={
          <div className="ml-auto flex flex-wrap items-center gap-3">
            <Button type="button" variant="ghost" onClick={() => setDeactivateTarget(null)}>
              Cancel
            </Button>
            <Button
              type="button"
              onClick={() => deactivateTarget && void changeStatus(deactivateTarget)}
              leadingIcon={<UserX className="h-4 w-4" />}
            >
              Deactivate
            </Button>
          </div>
        }
      >
        {deactivateTarget ? (
          <ul className="space-y-2 text-[0.875rem] leading-relaxed text-content-muted">
            {deactivateQuestion(deactivateTarget.role).points.map((point) => (
              <li key={point} className="flex items-start gap-2.5">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-jade-600" aria-hidden />
                {point}
              </li>
            ))}
          </ul>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(endTarget)}
        onClose={closeEndDialog}
        size="sm"
        eyebrow="Deactivate Teacher"
        title={endTarget ? endTarget.person.fullName : ""}
        footer={
          <div className="ml-auto flex flex-wrap items-center gap-3">
            <Button type="button" variant="ghost" onClick={closeEndDialog} disabled={ending}>
              Cancel
            </Button>
            <Button
              type="button"
              onClick={handleEndClassesAndDeactivate}
              loading={ending}
              loadingLabel="Deactivating"
              leadingIcon={<UserX className="h-4 w-4" />}
            >
              {endCopy?.confirm ?? "End Classes and Deactivate"}
            </Button>
          </div>
        }
      >
        {endTarget && endCopy ? (
          <div className="space-y-4">
            <p className="text-[0.9375rem] leading-relaxed text-content text-pretty">
              Deactivating {endTarget.person.fullName} also ends {endTarget.sections.length === 1 ? "this class" : "these classes"}{" "}
              today:
            </p>
            <ul className="space-y-2 text-[0.875rem] leading-relaxed text-content-muted">
              {endTarget.sections.map((s) => (
                <li key={s.id} className="flex items-start gap-2.5">
                  <Check className="mt-0.5 h-4 w-4 shrink-0 text-jade-600" aria-hidden />
                  {s.label}
                </li>
              ))}
            </ul>
            <p className="flex items-start gap-2.5 rounded-2xl border border-saffron-200 bg-saffron-50 p-3 text-[0.8125rem] font-medium leading-relaxed text-saffron-900">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              <span>
                {endCopy.lead}
                {endCopy.waiting ? ` ${endCopy.waiting}` : ""}
                {endCopy.listed ? ` ${endCopy.listed}` : ""} {endCopy.reactivation}
              </span>
            </p>
            {endError ? (
              <p role="alert" className="flex items-start gap-2 text-[0.8125rem] font-medium text-coral-700">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                {endError}
              </p>
            ) : null}
          </div>
        ) : null}
      </Modal>

      <Card className="animate-fade-up animation-delay-70">
        {/* Primary dimension: which role. Each role has its own columns, its
            own code scheme (STU-/TCH-), and its own create form, so it's the
            top-level switch rather than a filter chip buried in the table.
            A labelled group of pressed/unpressed buttons rather than an ARIA
            tablist: a tablist promises arrow-key navigation, and three
            buttons are simpler to get right as plain Tab stops. */}
        <div className="flex flex-wrap items-center gap-2 border-b border-line bg-surface-muted/60 px-5 py-3 sm:px-6">
          <div role="group" aria-label="Account type" className="flex flex-wrap items-center gap-2">
            {availableRoles.map((role) => {
              const pressed = activeRole === role;
              return (
                <button
                  key={role}
                  type="button"
                  aria-pressed={pressed}
                  onClick={() => setActiveRole(role)}
                  className={cn(
                    "flex h-11 items-center gap-2 rounded-2xl px-4 text-[0.875rem] font-semibold transition duration-200 ease-spring",
                    pressed
                      ? "bg-brand-gradient text-content-inverse shadow-brand"
                      : "border border-line-strong bg-surface text-content-muted hover:border-brand-300 hover:text-content",
                  )}
                >
                  {ROLE_LABEL[role]}
                  {/* Count pill: white on the pressed tab's white/20 wash over
                      brand-700 is 5.8:1; ink-700 on ink-100 is 8.6:1. */}
                  <span
                    className={cn(
                      "min-w-6 rounded-full px-2 py-0.5 text-center text-[0.6875rem] font-bold tabular",
                      pressed ? "bg-white/20" : "bg-ink-100 text-ink-700",
                    )}
                  >
                    {hasLoaded ? roleCounts[role].total : "–"}
                  </span>
                </button>
              );
            })}
          </div>
          {schoolLabel ? (
            <span className="ml-auto hidden max-w-[16rem] truncate text-[0.8125rem] font-medium text-content-subtle sm:inline">
              {schoolLabel}
            </span>
          ) : null}
          <button
            type="button"
            onClick={loadPeople}
            disabled={loading}
            aria-label="Refresh roster"
            title="Refresh"
            className={cn(
              "inline-flex h-9 w-9 items-center justify-center rounded-full text-content-subtle transition hover:bg-surface-muted hover:text-content disabled:cursor-progress",
              schoolLabel ? "sm:ml-0 ml-auto" : "ml-auto",
            )}
          >
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} aria-hidden />
          </button>
        </div>

        {/* Secondary dimension: Roster (view/manage) vs. Add People (create). */}
        {activeRole === "ADMIN" ? (
        <div className="flex items-center gap-2 border-b border-line px-5 py-3 sm:px-6">
          {/* Teachers and students are added from the workbook on Onboarding: one way, not two. Only a School Admin is added one at a time. */}
          <div role="group" aria-label="View" className="flex items-center gap-1.5">
            <button type="button" aria-pressed={mode === "roster"} onClick={() => setMode("roster")} className={segmentClass(mode === "roster")}>
              <Users className="h-3.5 w-3.5" aria-hidden />
              Roster
            </button>
            <button type="button" aria-pressed={mode === "add"} onClick={() => setMode("add")} className={segmentClass(mode === "add")}>
              <UserPlus className="h-3.5 w-3.5" aria-hidden />
              Add a School Admin
            </button>
          </div>
        </div>
        ) : null}

        {loadError ? (
          <p role="alert" className="flex items-start gap-2 px-5 pt-4 text-[0.8125rem] font-medium text-coral-700 sm:px-6">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
            {loadError}
          </p>
        ) : null}

        <div className="p-5 sm:p-6">
          {mode === "roster" || activeRole !== "ADMIN" ? (
            <RosterTable
              role={activeRole}
              people={people.filter((p) => p.role === activeRole)}
              loading={loading && !hasLoaded}
              togglingId={togglingId}
              onToggleStatus={handleStatusToggle}
              onUnlock={handleUnlock}
              onEdit={(person) => {
                setSavedNote(null);
                setEditTarget(person);
              }}
              onResetPassword={(person) => {
                setResetError(null);
                setResetTarget(person);
              }}
              onResetTwoFactor={isPlatformAdmin ? (person) => setTwoFactorTarget(person) : undefined}
              onAddFirst={activeRole === "ADMIN" ? () => setMode("add") : undefined}
            />
          ) : (
            <AddPeoplePanel
              role={activeRole}
              isPlatformAdmin={isPlatformAdmin}
              schoolId={schoolId}
              onCreated={(person) => {
                setHandover({ kind: "created", person });
                loadPeople();
              }}
            />
          )}
        </div>
      </Card>
    </div>
  );
}

/** Placeholder rows in the table's own shape, so the first load doesn't
 *  reflow the card from one line of text into a full table. */
function RosterSkeleton() {
  return (
    <div aria-busy="true" className="space-y-4">
      <span className="sr-only" role="status">
        Loading roster
      </span>
      <div className="flex gap-2">
        <span aria-hidden className="h-10 flex-1 animate-pulse rounded-xl bg-ink-100" />
        <span aria-hidden className="hidden h-10 w-48 animate-pulse rounded-full bg-ink-100 sm:block" />
      </div>
      <div aria-hidden className="overflow-hidden rounded-2xl border border-line">
        <div className="h-10 bg-surface-muted" />
        {[0, 1, 2, 3, 4].map((row) => (
          <div key={row} className="flex items-center gap-3 border-t border-line px-4 py-3">
            <span className="h-8 w-8 shrink-0 animate-pulse rounded-full bg-ink-100" />
            <span className="h-3 w-40 animate-pulse rounded-full bg-ink-100" />
            <span className="ml-auto h-3 w-24 animate-pulse rounded-full bg-ink-100" />
          </div>
        ))}
      </div>
    </div>
  );
}

function RosterTable({
  role,
  people,
  loading,
  togglingId,
  onToggleStatus,
  onUnlock,
  onEdit,
  onResetPassword,
  onResetTwoFactor,
  onAddFirst,
}: {
  role: PersonRole;
  people: Person[];
  loading: boolean;
  togglingId: string | null;
  onToggleStatus: (person: Person) => void;
  onUnlock: (person: Person) => void;
  onEdit: (person: Person) => void;
  onResetPassword: (person: Person) => void;
  /** Only for a Super Admin, and only offered on a School Admin with two-factor on. */
  onResetTwoFactor?: (person: Person) => void;
  onAddFirst?: () => void;
}) {
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [page, setPage] = useState(1);

  useEffect(() => {
    setPage(1);
  }, [role, search, statusFilter]);

  const statusCounts = useMemo(() => {
    const active = people.filter((p) => p.isActive).length;
    return { all: people.length, active, inactive: people.length - active };
  }, [people]);

  const filtered = useMemo(() => {
    const term = search.trim().toLowerCase();
    return people.filter((p) => {
      if (statusFilter === "active" && !p.isActive) return false;
      if (statusFilter === "inactive" && p.isActive) return false;
      if (!term) return true;
      return (
        p.fullName.toLowerCase().includes(term) ||
        (p.email ?? "").toLowerCase().includes(term) ||
        (p.code ?? "").toLowerCase().includes(term)
      );
    });
  }, [people, search, statusFilter]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const pageSafe = Math.min(page, totalPages);
  const pageRows = filtered.slice((pageSafe - 1) * PAGE_SIZE, pageSafe * PAGE_SIZE);

  if (loading) {
    return <RosterSkeleton />;
  }

  if (people.length === 0) {
    return (
      <EmptyState
        illustration={<RosterIllustration />}
        status={{ label: "No Accounts Yet", tone: "neutral" }}
        title={`No ${ROLE_LABEL[role].toLowerCase()} yet`}
        description={
          role === "STUDENT"
            ? "Upload the school workbook on the Onboarding tab. Each student gets a student code to sign in with."
            : role === "TEACHER"
              ? "Upload the school workbook on the Onboarding tab. Each teacher gets a teacher code to sign in with."
              : "A school admin manages this school’s teachers, students and calendar. Create the first one here."
        }
        actions={
          onAddFirst ? (
            <Button type="button" size="sm" leadingIcon={<UserPlus className="h-4 w-4" />} onClick={onAddFirst}>
              Add {ROLE_LABEL_SINGULAR[role]}
            </Button>
          ) : undefined
        }
      />
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-56 flex-1">
          <Search
            aria-hidden
            className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-content-faint"
          />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape" && search) {
                e.preventDefault();
                setSearch("");
              }
            }}
            // Visible placeholder, but a placeholder is not a label -- it
            // disappears on the first keystroke and some screen readers skip
            // it entirely.
            aria-label={`Search ${ROLE_LABEL[role].toLowerCase()}`}
            placeholder={
              role === "ADMIN"
                ? "Search school admins by name or email"
                : `Search ${ROLE_LABEL[role].toLowerCase()} by name, ${LOGIN_LABEL[role].toLowerCase()} or email`
            }
            className="h-10 w-full rounded-xl border border-line-field bg-surface pl-10 pr-10 text-[0.875rem] text-content shadow-xs outline-hidden transition placeholder:text-content-faint hover:border-ink-500 focus:border-brand-500 focus:shadow-focus [&::-webkit-search-cancel-button]:hidden"
          />
          {search ? (
            <button
              type="button"
              onClick={() => setSearch("")}
              aria-label="Clear search"
              className="absolute right-1.5 top-1/2 inline-flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-lg text-content-subtle transition hover:bg-surface-muted hover:text-content"
            >
              <X className="h-3.5 w-3.5" aria-hidden />
            </button>
          ) : null}
        </div>
        <div role="group" aria-label="Filter by status" className="flex items-center gap-1.5">
          {(["all", "active", "inactive"] as const).map((f) => {
            const pressed = statusFilter === f;
            return (
              <button
                key={f}
                type="button"
                aria-pressed={pressed}
                onClick={() => setStatusFilter(f)}
                className={cn(
                  "inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full px-3.5 text-[0.75rem] font-semibold transition",
                  pressed
                    ? "border border-brand-300 bg-surface-brand text-content-brand"
                    : "border border-line-strong bg-surface text-content-muted hover:border-brand-300",
                )}
              >
                {STATUS_FILTER_LABEL[f]}
                <span className={cn("tabular", pressed ? "text-brand-600" : "text-content-subtle")}>{statusCounts[f]}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Announced politely as the search narrows, so a screen-reader user
          hears the effect of typing without having to go looking for it. */}
      <p aria-live="polite" className="sr-only">
        {filtered.length} {filtered.length === 1 ? "result" : "results"}
      </p>

      {filtered.length === 0 ? (
        <div className="flex flex-col items-center gap-3 rounded-2xl border border-dashed border-line-strong px-6 py-10 text-center">
          <Search className="h-5 w-5 text-content-faint" aria-hidden />
          <p className="text-[0.875rem] font-semibold text-content">No {ROLE_LABEL[role].toLowerCase()} match that</p>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              setSearch("");
              setStatusFilter("all");
            }}
          >
            Clear Search and Filters
          </Button>
        </div>
      ) : (
        <>
          <Table caption={`${ROLE_LABEL[role]}, page ${pageSafe} of ${totalPages}`} minWidth="48rem">
              {/* content-subtle on surface-muted: 6.0:1. */}
              <thead className="bg-surface-muted text-[0.6875rem] font-bold uppercase tracking-eyebrow text-content-subtle">
                <tr>
                  <th scope="col" className="px-4 py-3">Name</th>
                  <th scope="col" className="px-4 py-3">{LOGIN_LABEL[role]}</th>
                  {role === "STUDENT" ? <th scope="col" className="px-4 py-3">Class</th> : null}
                  {role === "TEACHER" ? <th scope="col" className="px-4 py-3">Designation</th> : null}
                  <th scope="col" className="px-4 py-3">Status</th>
                  <th scope="col" className="px-4 py-3 text-right">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {pageRows.map((person) => (
                  <tr key={person.id} className="bg-surface transition-colors hover:bg-surface-muted/60">
                    <td className="px-4 py-3">
                      <span className="flex items-center gap-3">
                        {/* Initials give a long list something to scan by
                            besides the text itself. brand-700 on brand-50 is
                            9.3:1; the inactive ink-600 on ink-100, 6.3:1. */}
                        <span
                          aria-hidden
                          className={cn(
                            "flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[0.6875rem] font-bold ring-1 ring-inset",
                            person.isActive ? "bg-brand-50 text-brand-700 ring-brand-100" : "bg-ink-100 text-ink-600 ring-ink-200",
                          )}
                        >
                          {initialsFromName(person.fullName)}
                        </span>
                        <span className={cn("font-semibold", person.isActive ? "text-content" : "text-content-muted")}>
                          {person.fullName}
                        </span>
                      </span>
                    </td>
                    <td className="px-4 py-3 font-mono text-[0.75rem] text-content-muted">
                      {loginIdFor(person.role, person.code, person.email) || "—"}
                      {/* The email still signs them in, so it is still
                          shown -- as the alternative, not as the login.
                          content-subtle on white: 6.4:1. */}
                      {person.role !== "ADMIN" && person.code && person.email ? (
                        <span className="mt-0.5 block font-sans text-[0.6875rem] text-content-subtle">or {person.email}</span>
                      ) : null}
                    </td>
                    {role === "STUDENT" ? (
                      <td className="px-4 py-3 text-content-muted">
                        {person.className ? `${person.className}${person.section ? ` ${person.section}` : ""}` : "—"}
                        {person.rollNumber ? (
                          <span className="mt-0.5 block text-[0.6875rem] text-content-subtle">Roll {person.rollNumber}</span>
                        ) : null}
                      </td>
                    ) : null}
                    {role === "TEACHER" ? (
                      <td className="px-4 py-3 text-content-muted">{person.designation || "—"}</td>
                    ) : null}
                    <td className="px-4 py-3">
                      {/* Inactive is neutral, not coral: coral is this
                          system's error colour, and a deactivated account is
                          a deliberate state, not a fault. */}
                      <span className="flex flex-wrap items-center gap-1.5">
                        <Badge tone={person.isActive ? "success" : "neutral"} dot size="sm">
                          {person.isActive ? "Active" : "Inactive"}
                        </Badge>
                        {/* Five wrong passwords: the sign-in is shut for a
                            few minutes (A-021). Amber, not coral -- it opens
                            on its own, and Unlock opens it now. */}
                        {person.isLocked ? (
                          <Badge tone="warning" dot size="sm">
                            Locked
                          </Badge>
                        ) : null}
                      </span>
                    </td>
                    <td data-unlabelled className="px-4 py-3">
                      <span className="flex flex-wrap items-center justify-end gap-2">
                        {/* The answer to "I've forgotten my password"
                            (3 Oct 2026): the sign-in page sends people to
                            their school admin, and this is what the admin
                            presses. Only for an account that can sign in --
                            an inactive one is reactivated first, and the
                            server says the same if asked. `tinted`, as the
                            row's standing action; Deactivate beside it stays
                            the quiet one. */}
                        <Button
                          type="button"
                          variant="tinted"
                          size="sm"
                          aria-label={`Edit ${person.fullName}'s details`}
                          leadingIcon={<Pencil className="h-3.5 w-3.5" />}
                          disabled={Boolean(togglingId)}
                          onClick={() => onEdit(person)}
                        >
                          Edit
                        </Button>
                        {person.isActive && person.isLocked ? (
                          <Button
                            type="button"
                            variant="tinted"
                            size="sm"
                            aria-label={`Unlock ${person.fullName}'s sign-in`}
                            leadingIcon={<LockOpen className="h-3.5 w-3.5" />}
                            loading={togglingId === person.id}
                            loadingLabel="Unlocking"
                            disabled={Boolean(togglingId) && togglingId !== person.id}
                            onClick={() => onUnlock(person)}
                          >
                            Unlock
                          </Button>
                        ) : null}
                        {person.isActive ? (
                          <Button
                            type="button"
                            variant="tinted"
                            size="sm"
                            aria-label={`Reset ${person.fullName}'s password`}
                            leadingIcon={<KeyRound className="h-3.5 w-3.5" />}
                            disabled={Boolean(togglingId)}
                            onClick={() => onResetPassword(person)}
                          >
                            Reset Password
                          </Button>
                        ) : null}
                        {/* NEW-P3-1: an admin who has lost their phone and
                            their backup codes. Only where there is
                            two-factor to reset. */}
                        {onResetTwoFactor && person.role === "ADMIN" && person.isActive && person.twoFactor ? (
                          <Button
                            type="button"
                            variant="tinted"
                            size="sm"
                            aria-label={`Reset ${person.fullName}'s two-factor`}
                            leadingIcon={<ShieldOff className="h-3.5 w-3.5" />}
                            disabled={Boolean(togglingId)}
                            onClick={() => onResetTwoFactor(person)}
                          >
                            Reset Two-Factor
                          </Button>
                        ) : null}
                        <Button
                          type="button"
                          variant={person.isActive ? "ghost" : "secondary"}
                          size="sm"
                          aria-label={`${person.isActive ? "Deactivate" : "Reactivate"} ${person.fullName}`}
                          leadingIcon={person.isActive ? <UserX className="h-3.5 w-3.5" /> : <Check className="h-3.5 w-3.5" />}
                          loading={togglingId === person.id}
                          loadingLabel={person.isActive ? "Deactivating" : "Reactivating"}
                          disabled={Boolean(togglingId) && togglingId !== person.id}
                          onClick={() => onToggleStatus(person)}
                        >
                          {person.isActive ? "Deactivate" : "Reactivate"}
                        </Button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
          </Table>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <p className="text-[0.75rem] text-content-subtle tabular">
              {totalPages > 1 ? (
                <>
                  Showing {(pageSafe - 1) * PAGE_SIZE + 1}&ndash;{Math.min(pageSafe * PAGE_SIZE, filtered.length)} of{" "}
                  {filtered.length}
                </>
              ) : (
                <>
                  {filtered.length} {filtered.length === 1 ? "account" : "accounts"}
                </>
              )}
            </p>
            {totalPages > 1 ? (
              <nav aria-label="Roster pages" className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={pageSafe <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  leadingIcon={<ChevronLeft className="h-3.5 w-3.5" />}
                >
                  Previous
                </Button>
                <span className="text-[0.75rem] font-semibold text-content-muted tabular">
                  Page {pageSafe} of {totalPages}
                </span>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={pageSafe >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  trailingIcon={<ChevronRight className="h-3.5 w-3.5" />}
                >
                  Next
                </Button>
              </nav>
            ) : null}
          </div>
        </>
      )}
    </div>
  );
}

/**
 * The one moment a password is ever visible: a new account's, or the
 * temporary one from a reset. It is random, stored only as a hash
 * (routes_roster.py, A1 fix), and no endpoint can show it again -- so the
 * callout says so, and moves itself into view. It renders above the card
 * while the form or the row that produced it sits further down; on a phone
 * it would otherwise appear entirely off-screen.
 *
 * Says what happens next for each kind (3 Oct 2026): until then it told the
 * admin "they can change it from their profile menu", which was optional
 * advice. It is now a rule the server enforces -- the password is temporary,
 * and its owner chooses their own at first sign-in.
 */
function HandoverCallout({
  handover,
  onDismiss,
  onViewRoster,
}: {
  handover: Handover;
  onDismiss: () => void;
  onViewRoster?: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const isReset = handover.kind !== "created";
  const fullName = handover.kind === "created" ? handover.person.fullName : handover.reset.fullName;
  const role = handover.kind === "created" ? handover.person.role : handover.reset.role;
  const loginId =
    handover.kind === "created"
      ? loginIdFor(handover.person.role, handover.person.code, handover.person.email)
      : handover.reset.signInWith || "";
  const password = handover.kind === "created" ? handover.person.initialPassword : handover.reset.temporaryPassword;
  const personId = handover.kind === "created" ? handover.person.id : handover.reset.id;

  useEffect(() => {
    // "nearest" scrolls only as far as needed, and not at all if it's
    // already on screen.
    ref.current?.scrollIntoView({ block: "nearest" });
    setCopied(false);
  }, [personId, password]);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(`${loginLabelFor(role, loginId)}: ${loginId}\nPassword: ${password}`);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard can be blocked -- the credentials are already visible on screen.
    }
  }

  const next = whatHappensNext(role, handover.kind);
  const practiceNote =
    handover.kind === "created"
      ? practiceAddedNote(handover.person.practiceAdded, placeOf(handover.person.className, handover.person.section))
      : null;
  const heading =
    handover.kind === "code"
      ? `New code and first password for ${fullName}`
      : handover.kind === "twoFactor"
        ? `Two-factor reset: temporary password for ${fullName}`
        : isReset
        ? `Temporary password for ${fullName}`
        : `${ROLE_LABEL_SINGULAR[role]} account created for ${fullName}`;

  return (
    // Not role="status" on the whole callout: that would have a screen
    // reader read out the password, aloud, the moment it appeared -- and
    // again each time a second reset replaced it. The hidden line below
    // announces that credentials are showing, and for whom; the password
    // itself is read only when the person moves to it.
    <div
      ref={ref}
      className="scroll-mt-24 space-y-4 rounded-3xl border border-jade-200 bg-jade-50 p-5 shadow-card animate-scale-in sm:p-6"
    >
      <p role="status" className="sr-only">
        {heading}. Sign-in details are shown below, this once.
      </p>
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-jade-500 text-white shadow-xs">
            {isReset ? <KeyRound className="h-4 w-4" aria-hidden /> : <Check className="h-4 w-4" aria-hidden />}
          </span>
          <div>
            {/* jade-900 on jade-50: 11.1:1; jade-800, 8.9:1. */}
            <p className="text-[0.9375rem] font-bold text-jade-900">{heading}</p>
            <p className="mt-1 text-[0.8125rem] leading-relaxed text-jade-800 text-pretty">
              {handover.kind === "reset" ? "Their old password no longer works and they have been signed out everywhere. " : ""}
              {handover.kind === "code" ? "Their old code and first password no longer work. " : ""}
              {handover.kind === "twoFactor"
                ? "Their two-factor and old password no longer work, and they have been signed out everywhere. "
                : ""}
              Share these sign-in details securely. The password is shown only this once. {next}
              {practiceNote ? ` ${practiceNote}` : ""}
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dismiss"
          className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-jade-700 transition hover:bg-jade-100 hover:text-jade-900"
        >
          <X className="h-4 w-4" aria-hidden />
        </button>
      </div>
      {/* Was text-jade-950, a step the palette doesn't have -- Tailwind
          generated no class for it, so this text silently fell back to the
          inherited colour. jade-900 on the white/70 wash: 11.6:1. */}
      <dl className="grid gap-2 rounded-2xl bg-white/70 p-3.5 font-mono text-[0.8125rem] text-jade-900 ring-1 ring-inset ring-jade-100 sm:grid-cols-2">
        <div className="flex min-w-0 items-baseline gap-2">
          <dt className="shrink-0 font-sans text-[0.6875rem] font-bold uppercase tracking-eyebrow text-jade-700">{loginLabelFor(role, loginId)}</dt>
          <dd className="min-w-0 select-all break-all font-semibold">{loginId}</dd>
        </div>
        <div className="flex min-w-0 items-baseline gap-2">
          <dt className="shrink-0 font-sans text-[0.6875rem] font-bold uppercase tracking-eyebrow text-jade-700">Password</dt>
          <dd className="min-w-0 select-all break-all font-semibold">{password}</dd>
        </div>
      </dl>
      <div className="flex flex-wrap gap-3">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          leadingIcon={copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
          onClick={handleCopy}
        >
          {copied ? "Copied" : "Copy Sign-In Details"}
        </Button>
        {onViewRoster ? (
          <Button type="button" variant="ghost" size="sm" onClick={onViewRoster}>
            View in Roster
          </Button>
        ) : null}
      </div>
    </div>
  );
}

function AddPeoplePanel({
  role,
  isPlatformAdmin,
  schoolId,
  onCreated,
}: {
  role: PersonRole;
  isPlatformAdmin: boolean;
  schoolId: string;
  onCreated: (person: CreatedPerson) => void;
}) {
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h3 className="font-display text-lg font-semibold text-content">
          Add {role === "STUDENT" ? "One Student" : role === "TEACHER" ? "One Teacher" : "a School Admin"}
        </h3>
        <p className="mt-1 text-[0.8125rem] text-content-muted">
          {role === "ADMIN"
            ? "They manage this school’s teachers, students and calendar, and set up two-factor at their first sign-in."
            : `For one late joiner. To add many ${role === "STUDENT" ? "students" : "teachers"} at once, use the workbook on the Set Up tab.`}
        </p>
      </div>
      <SinglePersonForm role={role} isPlatformAdmin={isPlatformAdmin} schoolId={schoolId} onCreated={onCreated} />
    </div>
  );
}

function SinglePersonForm({
  role,
  isPlatformAdmin,
  schoolId,
  onCreated,
}: {
  role: PersonRole;
  isPlatformAdmin: boolean;
  schoolId: string;
  onCreated: (person: CreatedPerson) => void;
}) {
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [className, setClassName] = useState("");
  const [section, setSection] = useState("");
  const [designation, setDesignation] = useState("");
  const [subjectSpecialization, setSubjectSpecialization] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // R4-2: a Super Admin gives their own code to issue a first password.
  const ownCode = useOwnCode(isPlatformAdmin);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    const notReady = ownCode.check();
    if (notReady) {
      setError(notReady);
      return;
    }
    setError(null);
    setSaving(true);
    try {
      const { data } = await api.post<CreatedPerson>("/roster/people", {
        ownCode: ownCode.payload(),
        role,
        fullName,
        email: email || undefined,
        schoolId: isPlatformAdmin ? schoolId : undefined,
        className: role === "STUDENT" ? className || undefined : undefined,
        section: role === "STUDENT" ? section || undefined : undefined,
        designation: role === "TEACHER" ? designation || undefined : undefined,
        subjectSpecialization: role === "TEACHER" ? subjectSpecialization || undefined : undefined,
      });
      onCreated(data);
      setFullName("");
      setEmail("");
      setClassName("");
      setSection("");
      setDesignation("");
      setSubjectSpecialization("");
      ownCode.reset();
    } catch (err) {
      setError(errorMessage(err, `add this ${ROLE_LABEL_SINGULAR[role].toLowerCase()}`));
      ownCode.clear();
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-5 rounded-3xl border border-line bg-surface-muted/40 p-5 sm:p-6">
      <div className="grid gap-4 sm:grid-cols-2">
        <TextField
          label="Full Name"
          required
          autoComplete="off"
          value={fullName}
          onChange={(e) => setFullName(e.target.value)}
          placeholder="e.g. Ananya Rao"
        />
        <TextField
          label={role === "ADMIN" ? "Email" : "Email (optional)"}
          type="email"
          autoComplete="off"
          required={role === "ADMIN"}
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          hint={role !== "ADMIN" ? "They can always use their code" : undefined}
          placeholder="name@school.example.com"
        />
      </div>
      {role === "STUDENT" ? (
        <div className="grid gap-4 sm:grid-cols-2">
          <TextField label="Class" value={className} onChange={(e) => setClassName(e.target.value)} placeholder="5" />
          <TextField label="Section" value={section} onChange={(e) => setSection(e.target.value)} placeholder="A" />
        </div>
      ) : null}
      {role === "TEACHER" ? (
        <div className="grid gap-4 sm:grid-cols-2">
          <TextField label="Designation" value={designation} onChange={(e) => setDesignation(e.target.value)} placeholder="TGT" />
          <TextField
            label="Subject"
            value={subjectSpecialization}
            onChange={(e) => setSubjectSpecialization(e.target.value)}
            placeholder="Mathematics"
          />
        </div>
      ) : null}

      <OwnCodeField
        id="addPersonOwnCode"
        ownCode={ownCode}
        issues="gives a first password"
        disabled={saving}
        invalid={Boolean(error)}
        describedBy={error ? "addPersonProblem" : undefined}
      />

      {error ? (
        <p id="addPersonProblem" role="alert" className="flex items-start gap-2 text-[0.8125rem] font-medium text-coral-700">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          {error}
        </p>
      ) : null}

      <div className="flex flex-wrap items-center gap-3 border-t border-line pt-5">
        <Button type="submit" loading={saving} loadingLabel="Creating" leadingIcon={<UserPlus className="h-4 w-4" />}>
          Create {ROLE_LABEL_SINGULAR[role]} Account
        </Button>
        <span className="text-[0.75rem] text-content-subtle">Sign-in details appear at the top once it&rsquo;s created.</span>
      </div>
    </form>
  );
}
