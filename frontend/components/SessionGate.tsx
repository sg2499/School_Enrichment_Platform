"use client";

import { Hourglass, LogOut, RotateCw, ServerCrash, Timer, TriangleAlert, UserRound, WifiOff } from "lucide-react";
import { PRODUCT_NAME } from "@/lib/brand";
import type { ErrorKind } from "@/lib/errors";
import type { ProtectedPage } from "@/lib/hooks/useProtectedPage";
import { signOutFailedMessage, tabConfirmMessage } from "@/lib/tabConfirm";
import { Button } from "@/components/ui/Button";
import { LoadingScreen } from "@/components/ui/LoadingScreen";
import { StatusScreen, type StatusSurface, type StatusTone } from "@/components/ui/StatusScreen";

const LOOK: Partial<Record<ErrorKind, { icon: React.ReactNode; eyebrow: string; tone: StatusTone }>> = {
  offline: { icon: <WifiOff />, eyebrow: "No connection", tone: "attention" },
  network: { icon: <WifiOff />, eyebrow: "Connection", tone: "attention" },
  timeout: { icon: <Hourglass />, eyebrow: "Connection", tone: "attention" },
  unavailable: { icon: <Hourglass />, eyebrow: "Starting up", tone: "attention" },
  rateLimited: { icon: <Timer />, eyebrow: "One moment", tone: "attention" },
  server: { icon: <ServerCrash />, eyebrow: "Our side", tone: "problem" },
};
const FALLBACK_LOOK = { icon: <TriangleAlert />, eyebrow: "Something went wrong", tone: "problem" as StatusTone };

/**
 * What a signed-in page shows until its session check says it may render
 * (lib/hooks/useProtectedPage.ts): the loading screen while the check runs
 * or a redirect is under way, and -- new on 3 Oct 2026 -- a screen of its
 * own when the check could not be made at all.
 *
 * That last case used to be indistinguishable from "not signed in": any
 * failure cleared the session and sent the person to the sign-in page. A
 * server that was still waking up therefore signed people out. Now they are
 * told what happened, in words written for their role, and can try again
 * from where they are.
 */
export function SessionGate({ session, surface = "paper" }: { session: ProtectedPage; surface?: StatusSurface }) {
  const { status, problem, retry } = session;
  if (status === "confirm" && session.confirming) {
    return <ConfirmStudent session={session} surface={surface} />;
  }
  if (status !== "unreachable" || !problem) {
    return <LoadingScreen surface={surface} />;
  }
  const look = LOOK[problem.kind] ?? FALLBACK_LOOK;
  return (
    <StatusScreen
      surface={surface}
      icon={look.icon}
      tone={look.tone}
      eyebrow={look.eyebrow}
      title={problem.title}
      message={problem.message}
      actions={
        <Button onClick={retry} leadingIcon={<RotateCw className="h-4 w-4" />}>
          Try Again
        </Button>
      }
      announce
      footnote={`This hasn't signed you out. Once ${PRODUCT_NAME} can be reached again, Try Again carries on from here.`}
    />
  );
}

/**
 * "Is this you?" (A-007, lib/tabConfirm.ts): a student page opened in a tab
 * this student has not used yet. On a shared computer the person looking
 * may be the next child, so nothing of the page is loaded until they say
 * who they are. Name and class only -- never the student code, which is
 * what a child signs in with.
 */
function ConfirmStudent({ session, surface }: { session: ProtectedPage; surface: StatusSurface }) {
  const { confirming, confirmIdentity, signOutOtherAccount, signingOut, signOutProblem } = session;
  if (!confirming) return <LoadingScreen surface={surface} />;
  return (
    <StatusScreen
      surface={surface}
      icon={<UserRound />}
      tone="brand"
      eyebrow="Shared computer"
      title="Is this you?"
      message={
        signOutProblem
          ? signOutFailedMessage(signOutProblem.message, signOutProblem.refused, confirming)
          : tabConfirmMessage(confirming)
      }
      actions={
        <>
          <Button onClick={confirmIdentity} disabled={signingOut}>
            Yes, Continue
          </Button>
          <Button
            variant="secondary"
            onClick={() => void signOutOtherAccount()}
            loading={signingOut}
            loadingLabel="Signing Out"
            leadingIcon={<LogOut className="h-4 w-4" />}
          >
            Not Me, Sign Out
          </Button>
        </>
      }
      announce
      footnote="On a computer other people use, sign out when you finish."
    />
  );
}
