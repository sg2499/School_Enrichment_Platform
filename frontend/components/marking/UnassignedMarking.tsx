"use client";

/**
 * Unassigned Marking (NEW-P4-4, 14 Dec 2026): the written work in a school
 * that no teacher can mark now, by class. lib/markingWithoutTeacher words
 * it; the server decides what is listed (marking_gap_service).
 *
 * A school admin marks each piece here: practice on the admin's attempt
 * page (the teacher's own marking workspace, components/tracker/
 * AttemptWorkspace), a mock paper on its Marking tab. A class with no
 * teacher also offers School Setup, to assign one. A Super Admin sees one
 * school's list, read-only on screen (Shailesh, 14 Dec 2026).
 */
import type { ReactNode } from "react";
import { ArrowRight, ClipboardCheck, GraduationCap } from "lucide-react";
import { useApiQuery } from "@/lib/hooks/useApiQuery";
import { formatInIndia } from "@/lib/dates";
import { formatDateTime } from "@/lib/tracker";
import {
  MARKING_WITHOUT_TEACHER_TITLE,
  REASON_LABEL,
  bySection,
  emptyCopy,
  kindLabel,
  pageDescription,
  reasonSentence,
  setByLabel,
  waitingLine,
  type GapItem,
  type GapResponse,
  type GapViewer,
} from "@/lib/markingWithoutTeacher";
import { PageHeader } from "@/components/ui/PageHeader";
import { Card, CardBody } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { ButtonLink } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { LoadError } from "@/components/ui/AlertBanner";
import { TableSkeleton } from "@/components/ui/Table";

/** "10 Mar 2026": the year matters, because some of this is last year's. */
function setOnDay(value: string | null): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return formatInIndia(date, { day: "numeric", month: "short", year: "numeric" });
}

function ItemRow({ item, viewer }: { item: GapItem; viewer: GapViewer }) {
  const setOn = setOnDay(item.setOn);
  const canMark = viewer === "ADMIN";
  return (
    <li className="space-y-3 rounded-2xl border border-line bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <p className="font-semibold text-content">{item.title ?? kindLabel(item.kind)}</p>
          <p className="text-sm text-content-muted">
            {kindLabel(item.kind)}
            {setOn ? ` · Set ${setOn}` : ""} · {setByLabel(item.setBy)}
          </p>
        </div>
        <span className="flex flex-wrap gap-2">
          <Badge tone="warning">{REASON_LABEL[item.reason]}</Badge>
          <Badge tone="neutral">{waitingLine(item)}</Badge>
        </span>
      </div>
      <p className="text-sm leading-relaxed text-content-muted">{reasonSentence(item.reason, viewer)}</p>
      {item.kind === "PRACTICE" ? (
        <ul className="space-y-2" aria-label={`Students waiting in ${item.title ?? "this practice"}`}>
          {item.attempts.map((attempt) => {
            const who = attempt.student ?? attempt.studentCode ?? "Student";
            const handedIn = formatDateTime(attempt.submittedAt);
            return (
              <li
                key={attempt.attemptId}
                className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-surface-muted px-3 py-2"
              >
                <span className="text-sm text-content">
                  <span className="font-semibold">{who}</span>
                  {attempt.studentCode && attempt.student ? (
                    <span className="font-mono text-content-subtle"> · {attempt.studentCode}</span>
                  ) : null}
                  <span className="text-content-muted">
                    {" "}
                    · {attempt.answersToMark} {attempt.answersToMark === 1 ? "answer" : "answers"} to mark
                    {handedIn ? ` · Handed in ${handedIn}` : ""}
                  </span>
                </span>
                {canMark ? (
                  <ButtonLink
                    href={`/admin/marking/attempts/${attempt.attemptId}`}
                    variant="secondary"
                    size="sm"
                    trailingIcon={<ArrowRight className="h-4 w-4" />}
                  >
                    Mark
                    <span className="sr-only"> {who}&apos;s answers</span>
                  </ButtonLink>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : canMark ? (
        <ButtonLink
          href={`/admin/papers/${item.id}?view=marking`}
          variant="secondary"
          size="sm"
          trailingIcon={<ArrowRight className="h-4 w-4" />}
        >
          Open Marking
          <span className="sr-only"> for {item.title ?? "this mock paper"}</span>
        </ButtonLink>
      ) : null}
    </li>
  );
}

export function UnassignedMarking({
  viewer,
  schoolId,
  picker,
}: {
  viewer: GapViewer;
  /** The school a Super Admin chose; a school admin's own is the server's. */
  schoolId?: string;
  /** The Super Admin's school picker, drawn inside the masthead. */
  picker?: ReactNode;
}) {
  const query = useApiQuery<GapResponse>(
    "/marking/without-teacher",
    schoolId ? { schoolId } : {},
    { action: "load the work waiting for marks" },
  );
  const data = query.data;
  const sections = data ? bySection(data.items) : [];
  const schoolName = data?.school.name ?? null;
  const anyNoTeacher = data?.items.some((i) => i.reason === "NO_TEACHER") ?? false;

  return (
    <div className="space-y-8">
      <PageHeader
        surface="masthead"
        eyebrow={viewer === "ADMIN" ? "School" : "Platform"}
        title={MARKING_WITHOUT_TEACHER_TITLE}
        description={pageDescription(viewer, schoolName)}
        stats={[
          {
            label: "Answers to Mark",
            value: query.problem ? "—" : data ? data.answersWaiting : null,
            tone: data && data.answersWaiting > 0 ? "attention" : undefined,
          },
          { label: "Classes", value: query.problem ? "—" : data ? sections.length : null },
        ]}
      >
        {picker}
      </PageHeader>

      {query.problem ? (
        <LoadError problem={query.problem} onRetry={query.reload} />
      ) : !data ? (
        <TableSkeleton label="Loading the work waiting for marks" rows={4} />
      ) : sections.length === 0 ? (
        <Card className="p-6">
          <EmptyState {...emptyCopy(viewer, schoolName)} />
        </Card>
      ) : (
        <div className="space-y-6">
          {viewer === "ADMIN" && anyNoTeacher ? (
            <Card tone="accent">
              <CardBody className="flex flex-wrap items-center justify-between gap-4 sm:p-6">
                <p className="max-w-2xl text-sm leading-relaxed text-content">
                  A class with no teacher can have one again in School Setup. Its new teacher marks this school year&apos;s
                  work there, so it leaves this page.
                </p>
                <ButtonLink href="/admin/setup" variant="tinted" leadingIcon={<GraduationCap className="h-4 w-4" />}>
                  Open School Setup
                </ButtonLink>
              </CardBody>
            </Card>
          ) : null}
          {sections.map((section) => (
            <Card key={section.key}>
              <CardBody className="space-y-4 sm:p-6">
                <h2 className="flex items-center gap-2 font-display text-lg font-semibold text-content">
                  <ClipboardCheck className="h-5 w-5 text-content-subtle" aria-hidden />
                  {section.label}
                </h2>
                <ul className="space-y-3">
                  {section.items.map((item) => (
                    <ItemRow key={`${item.kind}-${item.id}`} item={item} viewer={viewer} />
                  ))}
                </ul>
              </CardBody>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
