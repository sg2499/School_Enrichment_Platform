"use client";

/** One submitted attempt, for its teacher: components/tracker/AttemptWorkspace
 *  (moved there unchanged on 14 Dec 2026, NEW-P4-4, so a school admin marks
 *  on the same workspace). */
import { Suspense } from "react";
import { LoadingScreen } from "@/components/ui/LoadingScreen";
import { AttemptWorkspace } from "@/components/tracker/AttemptWorkspace";

export default function TrackerAttemptPage() {
  return (
    <Suspense fallback={<LoadingScreen />}>
      <AttemptWorkspace role="TEACHER" />
    </Suspense>
  );
}
