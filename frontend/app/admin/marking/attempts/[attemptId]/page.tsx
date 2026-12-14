"use client";

/** One practice attempt no teacher can mark now, for the school's admin to
 *  mark (NEW-P4-4, 14 Dec 2026): the teacher's own marking workspace,
 *  components/tracker/AttemptWorkspace. A Super Admin reads it only. */
import { Suspense } from "react";
import { LoadingScreen } from "@/components/ui/LoadingScreen";
import { AttemptWorkspace } from "@/components/tracker/AttemptWorkspace";

export default function AdminMarkingAttemptPage() {
  return (
    <Suspense fallback={<LoadingScreen />}>
      <AttemptWorkspace role="ADMIN" />
    </Suspense>
  );
}
