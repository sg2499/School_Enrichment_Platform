"use client";

/**
 * My Classes (#224) for a teacher: each section they teach, with how many
 * students it has, the practice and papers set, and the chapter the school's
 * calendar has running. Counts and dates only -- people are in Class
 * Analytics and the Practice Tracker. The one exception is the Locked Out
 * card (A-021, 1 Dec 2026): a child of the teacher's own sections whose
 * sign-in is shut after five wrong passwords, named so the teacher can open
 * it there and then. It shows only while someone is locked.
 */
import Link from "next/link";
import { useState } from "react";
import { LockOpen, RefreshCw } from "lucide-react";
import { api, errorMessage } from "@/lib/api";
import { useApiQuery } from "@/lib/hooks/useApiQuery";
import { dateRange, plural } from "@/lib/overview";
import { Card, CardBody, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { AlertBanner, LoadError } from "@/components/ui/AlertBanner";
import { unlockOutcome } from "@/lib/personEdit";
import { PageHeader } from "@/components/ui/PageHeader";
import { TableSkeleton } from "@/components/ui/Table";
import type { ChapterWindow, MyClass } from "@/types/overview";

function Chapter({ label, chapter }: { label: string; chapter: ChapterWindow | null }) {
  return (
    <div>
      <dt className="text-[0.6875rem] font-semibold uppercase tracking-wide text-content-subtle">{label}</dt>
      <dd className="mt-1 text-sm text-content">
        {chapter ? (
          <>
            <span className="font-semibold">
              {chapter.chapterNo}. {chapter.title}
            </span>
            <span className="block text-content-muted">{dateRange(chapter.start, chapter.end)}</span>
          </>
        ) : (
          <span className="text-content-muted">Nothing scheduled</span>
        )}
      </dd>
    </div>
  );
}

interface LockedStudent {
  id: string;
  fullName: string;
  className: string | null;
  section: string | null;
}

/** Students of the teacher's own sections who are locked out right now, each
 *  with Unlock (A-021). Unlock opens the sign-in and changes nothing else:
 *  the child signs in with their own password straight away. */
function LockedOut() {
  const locked = useApiQuery<{ students: LockedStudent[]; lockMinutes?: number }>("/roster/my-locked-students", {}, {
    action: "check whether any of your students are locked out",
  });
  const [busyId, setBusyId] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // Phase 6 F4: Unlock says it worked. Kept outside the card, which goes
  // once nobody is locked out, so the last unlock's sentence stays.
  const [unlocked, setUnlocked] = useState<string | null>(null);
  const students = locked.data?.students ?? [];
  const minutes = locked.data?.lockMinutes;

  async function unlock(student: LockedStudent) {
    if (busyId) return;
    setBusyId(student.id);
    setProblem(null);
    setUnlocked(null);
    try {
      await api.post(`/roster/my-students/${student.id}/unlock`);
      setUnlocked(unlockOutcome(student.fullName));
      locked.reload();
    } catch (err) {
      setProblem(errorMessage(err, `unlock ${student.fullName}'s sign-in`));
    } finally {
      setBusyId(null);
    }
  }

  if (locked.problem) return <LoadError problem={locked.problem} onRetry={locked.reload} />;
  const done = unlocked ? (
    <AlertBanner
      tone="success"
      message={unlocked}
      action={
        <Button type="button" variant="ghost" size="sm" onClick={() => setUnlocked(null)}>
          Dismiss
        </Button>
      }
    />
  ) : null;
  if (students.length === 0) return done;
  return (
    <>
      {done}
      <Card>
        <CardHeader className="flex-col items-start gap-1 [&>h3]:max-w-none">
          <CardTitle>Locked Out</CardTitle>
          <CardDescription>
            {students.length === 1 ? "One of your students can't sign in" : `${students.length} of your students can't sign in`}:
            five wrong passwords were typed with their code on one network, often by someone else, so it is shut there. It opens
            again by itself
            {minutes ? ` within ${plural(minutes, "minute")}` : " shortly"}, or you can unlock it now. Their password stays
            the same.
          </CardDescription>
        </CardHeader>
        <CardBody className="space-y-3">
          {problem ? (
            <p role="alert" className="text-sm text-coral-700">
              {problem}
            </p>
          ) : null}
          <ul className="divide-y divide-line">
            {students.map((s) => (
              <li key={s.id} className="flex flex-wrap items-center justify-between gap-3 py-2">
                <span className="text-sm">
                  <span className="font-semibold text-content">{s.fullName}</span>
                  {s.className ? (
                    <span className="text-content-muted"> &middot; Class {s.className}{s.section ? ` ${s.section}` : ""}</span>
                  ) : null}
                </span>
                <Button
                  type="button"
                  variant="tinted"
                  size="sm"
                  aria-label={`Unlock ${s.fullName}'s sign-in`}
                  leadingIcon={<LockOpen className="h-3.5 w-3.5" />}
                  loading={busyId === s.id}
                  loadingLabel="Unlocking"
                  disabled={Boolean(busyId) && busyId !== s.id}
                  onClick={() => void unlock(s)}
                >
                  Unlock
                </Button>
              </li>
            ))}
          </ul>
          <Button type="button" variant="ghost" size="sm" leadingIcon={<RefreshCw className="h-3.5 w-3.5" />} onClick={locked.reload}>
            Check Again
          </Button>
        </CardBody>
      </Card>
    </>
  );
}

export function MyClasses() {
  const mine = useApiQuery<{ classes: MyClass[] }>("/overview/my-classes", {}, { action: "load your classes" });
  const classes = mine.data?.classes ?? [];
  const value = (n: number) => (mine.problem ? "—" : mine.data ? n.toLocaleString("en-IN") : null);
  return (
    <div className="space-y-6">
      <PageHeader
        surface="masthead"
        eyebrow="Teaching"
        title="My Classes"
        description="The sections you teach, and what each has going on."
        stats={[
          { label: "Sections", value: value(classes.length) },
          { label: "Students", value: value(classes.reduce((n, c) => n + c.students, 0)) },
          { label: "Practice Running", value: value(classes.reduce((n, c) => n + c.practiceActive, 0)), hint: "Sets you have open" },
          { label: "Mock Papers", value: value(classes.reduce((n, c) => n + c.papers, 0)) },
        ]}
      />
      {mine.problem ? <LoadError problem={mine.problem} onRetry={mine.reload} /> : null}
      <LockedOut />
      {!mine.data && !mine.problem ? <TableSkeleton label="Loading your classes" rows={3} /> : null}
      {mine.data && classes.length === 0 ? (
        <Card className="p-6">
          <EmptyState
            title="No Sections Yet"
            description="Your school's admin gives you a section in School Setup. It will appear here as soon as they do."
          />
        </Card>
      ) : null}
      <div className="grid gap-4 lg:grid-cols-2">
        {classes.map((c) => (
          <Card key={c.id}>
            <CardHeader className="flex-col items-start gap-1 [&>h3]:max-w-none">
              <CardTitle>
                {c.className} {c.section}
              </CardTitle>
              <CardDescription>
                {[c.course, plural(c.students, "student")].filter(Boolean).join(" · ")}
              </CardDescription>
            </CardHeader>
            <CardBody className="space-y-4">
              <dl className="grid gap-4 sm:grid-cols-2">
                <Chapter label="Running Now" chapter={c.runningChapter} />
                <Chapter label="Up Next" chapter={c.nextChapter} />
              </dl>
              <p className="text-sm text-content-muted">
                {plural(c.practiceSet, "practice set")} set by you ({c.practiceActive} open) &middot; {plural(c.papers, "mock paper")}
              </p>
              <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm font-semibold">
                <Link className="text-brand-700 hover:underline" href="/teacher/assign">Assign Practice</Link>
                <Link className="text-brand-700 hover:underline" href="/teacher/tracker">Practice Tracker</Link>
                <Link className="text-brand-700 hover:underline" href="/teacher/analytics">Class Analytics</Link>
              </div>
            </CardBody>
          </Card>
        ))}
      </div>
    </div>
  );
}
