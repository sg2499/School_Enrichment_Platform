"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api, describeApiError } from "@/lib/api";
import { adminSecondTry, clearSession, PASSWORD_CHANGE_PATH, SECURITY_SETUP_PATH, setSession } from "@/lib/auth";
import { describeError, isOutage, wasRefused, type DescribedError } from "@/lib/errors";
import { pageOpenedFor } from "@/lib/pagePerson";
import { clearSignedOutNotice, rememberSignedOut } from "@/lib/sessionNotice";
import { signedInAgain } from "@/lib/sessionHold";
import { confirmTab, forgetTab, needsTabConfirmation } from "@/lib/tabConfirm";
import type { CurrentUser, UserRole } from "@/types/auth";

/** Every role-scoped dashboard page calls this once. It doesn't trust the
 * localStorage-stored profile for authorization -- that's display-only,
 * see lib/auth.ts's file comment -- it always re-validates against
 * GET /api/auth/me, which checks the real httpOnly session cookie
 * server-side. A stale/expired/wrong-role session redirects to /login
 * rather than rendering anything.
 *
 * Deliberately does NOT call setActiveRole(requiredRole) up front (18 Aug
 * 2026 fix -- this used to, and it was a real bug): `requiredRole` here is
 * "ADMIN" for BOTH admin variants (see the module-level comment on any
 * admin page calling this), never the actual signed-in role. Calling
 * setActiveRole with that generic value would overwrite the ACTIVE_ROLE_KEY
 * fallback lib/auth.ts falls back to outside a role-prefixed path -- which
 * is shared localStorage, not per-tab -- to "ADMIN" even for a SUPER_ADMIN
 * session, silently mislabeling it. setSession(data) below already does
 * the equivalent once the REAL role is known from the server response, so
 * nothing is lost by waiting.
 */
// ADMIN/SUPER_ADMIN accounts must have 2FA enabled before they can use
// anything else (2026-08-19 security hardening, Shailesh: "Yes, mandatory
// for both"). The backend enforces this on every other endpoint too (see
// dependencies.py's MANDATORY_2FA_ROLES check) -- this redirect is the UX
// layer on top of that, so a not-yet-enrolled admin lands on the setup
// screen instead of a wall of 403s.
const MANDATORY_2FA_ROLES: UserRole[] = ["ADMIN", "SUPER_ADMIN"];
// What the session check is for, in each role's own words. Completes "We
// couldn't ..." when the check cannot be made (see `problem` below).
const OPENING: Record<UserRole, string> = {
  STUDENT: "open your learning space",
  TEACHER: "open your teaching workspace",
  ADMIN: "open your control centre",
  SUPER_ADMIN: "open your control centre",
};

// Shown on the sign-in page when a signed-in person opens a page that
// belongs to a different role's workspace.
const WRONG_WORKSPACE: Record<UserRole, string> = {
  STUDENT: "That page is part of the student workspace. Sign in with a student account to open it.",
  TEACHER: "That page is part of the teacher workspace. Sign in with a teacher account to open it.",
  ADMIN: "That page is part of the admin workspace. Sign in with an admin account to open it.",
  SUPER_ADMIN: "That page is part of the admin workspace. Sign in with an admin account to open it.",
};

// A check that fails because the server could not be reached is tried again
// quietly before anyone is told. The usual cause is the server waking after
// a quiet spell or a deploy swapping it over, and both pass in seconds --
// the loading screen already says "Still connecting" by then.
const RETRY_DELAYS_MS = [1500, 4000];

export interface UseProtectedPageOptions {
  /** The security-setup page itself passes this so an admin who hasn't
   *  enrolled yet can actually reach the page that lets them enroll,
   *  instead of being bounced back to itself forever. */
  allowWithoutTwoFactor?: boolean;
  /** Same idea as allowWithoutTwoFactor, for the forced-password-change
   *  gate below. Passed by the pages that host the form itself: the admin
   *  security page, and the teacher and student set-password screens. */
  allowWithoutPasswordChange?: boolean;
}

export type ProtectedPageStatus =
  | "loading"
  | "ready"
  | "redirecting"
  /** The session could not be checked: the server did not answer. Nothing
   *  is known about the session itself, so nobody is signed out -- the page
   *  shows `problem` with a way to try again (components/SessionGate.tsx). */
  | "unreachable"
  /** A student page opened in a tab this student has not used yet (A-007,
   *  lib/tabConfirm.ts): "Is this you?" is asked before the page loads
   *  anything, because on a shared computer the person looking may be the
   *  next child. `confirming` says who is signed in. */
  | "confirm";

export interface ProtectedPage {
  user: CurrentUser | null;
  status: ProtectedPageStatus;
  /** Set only when status is "unreachable". */
  problem: DescribedError | null;
  /** Runs the check again from the start. */
  retry: () => void;
  /** Set only when status is "confirm": who this tab is signed in as. */
  confirming: CurrentUser | null;
  /** "Yes, that's me": remembers this tab and carries on. */
  confirmIdentity: () => void;
  /** "Not me": signs that account out and goes to the sign-in page. */
  signOutOtherAccount: () => Promise<void>;
  /** True while signOutOtherAccount is under way. */
  signingOut: boolean;
  /** Why signing that account out did not work, if it didn't; `refused`
   *  when the server said no (the account is certainly still signed in),
   *  false when no answer came (it may or may not be). */
  signOutProblem: { message: string; refused: boolean } | null;
}

export function useProtectedPage(requiredRole: UserRole, options: UseProtectedPageOptions = {}): ProtectedPage {
  const router = useRouter();
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [status, setStatus] = useState<ProtectedPageStatus>("loading");
  const [problem, setProblem] = useState<DescribedError | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [confirming, setConfirming] = useState<CurrentUser | null>(null);
  const [signingOut, setSigningOut] = useState(false);
  const [signOutProblem, setSignOutProblem] = useState<{ message: string; refused: boolean } | null>(null);
  const { allowWithoutTwoFactor = false, allowWithoutPasswordChange = false } = options;

  useEffect(() => {
    let cancelled = false;
    let retryTimer: number | undefined;

    function check(retriesUsed: number, askAsAdmin?: "ADMIN" | "SUPER_ADMIN") {
      // Settled before asking: a refusal clears this tab's stored profile
      // (lib/api.ts handleSessionEnded), after which the guess would differ.
      const secondTry = requiredRole === "ADMIN" && !askAsAdmin ? adminSecondTry() : null;
      api
        .get<CurrentUser>("/auth/me", {
          pageSessionCheck: true,
          // A student page's opening check is not the student doing
          // anything (A-007): on a shared computer it may be the next child
          // opening the first one's page from the history, and that must not
          // give the first child's session another half hour. The page's
          // own requests, once it is past "Is this you?", count as usual.
          // A teacher page's opening check likewise (NEW-A007-1): teachers
          // have an idle limit too, and opening a page from the history of a
          // staffroom computer is not the teacher doing anything.
          headers:
            requiredRole === "STUDENT" || requiredRole === "TEACHER"
              ? { "x-background-request": "1" }
              : askAsAdmin
                ? { "X-Auth-Role": askAsAdmin }
                : undefined,
        })
        .then(({ data }) => {
          if (cancelled) return;
          // Answered as the other admin: the first guess's "not signed in"
          // notice is not true of this tab.
          if (askAsAdmin) clearSignedOutNotice();
          const normalizedRole = data.role === "SUPER_ADMIN" ? "ADMIN" : data.role;
          if (normalizedRole !== requiredRole) {
            // Signed in, but as someone this page isn't for. Their session is
            // left alone (it is perfectly good in its own workspace); the
            // sign-in page says why it is showing.
            rememberSignedOut({ message: WRONG_WORKSPACE[requiredRole] });
            setStatus("redirecting");
            router.replace("/login");
            return;
          }
          // A-007: before anything else this page would do or show -- the
          // forced password change included, which would otherwise let the
          // next child set the first child's password.
          if (needsTabConfirmation(data)) {
            // "Not Me, Sign Out" signs out the student named on this screen
            // and nobody who has signed in since (R6-1).
            pageOpenedFor(data);
            setConfirming(data);
            setStatus("confirm");
            return;
          }
          // Checked before the 2FA gate below, same order as the backend
          // (dependencies.py's get_current_user): a brand-new admin should
          // replace their default password before being walked into 2FA
          // setup, not the other way around.
          if (!allowWithoutPasswordChange && data.mustChangePassword && PASSWORD_CHANGE_PATH[data.role]) {
            setSession(data);
            setStatus("redirecting");
            router.replace(PASSWORD_CHANGE_PATH[data.role]);
            return;
          }
          if (!allowWithoutTwoFactor && MANDATORY_2FA_ROLES.includes(data.role) && !data.twoFactorEnabled) {
            setSession(data);
            setStatus("redirecting");
            router.replace(`${SECURITY_SETUP_PATH}?setup=required`);
            return;
          }
          setSession(data);
          setUser(data);
          setProblem(null);
          setStatus("ready");
          // A page that opened signed in: any earlier refusal this tab was
          // holding for, or a sign-out it was leaving for (lib/sessionHold.ts),
          // is over.
          signedInAgain();
        })
        .catch((error) => {
          if (cancelled) return;

          const described = describeApiError(error, OPENING[requiredRole]);

          // A fresh /admin tab only guessed which admin it is (lib/adminVariant.ts).
          // Refused as not signed in: ask once as the other admin before
          // deciding; whichever answers pins the tab (setSession). NEW-R3S1-1.
          if (described.kind === "session" && secondTry) {
            check(retriesUsed, secondTry);
            return;
          }

          // Only two kinds of answer say anything about this person: "you
          // are not signed in" and "you may not be here". Everything else --
          // no connection, a timeout, a gateway answering for a server that
          // is still waking up, a crash, a rate limit -- says nothing about
          // their session, so it must not cost them their session. Before
          // 3 Oct 2026 every failure here cleared it and sent them to the
          // sign-in page: a server that was merely starting up signed people
          // out, to a form that gave no hint anything had gone wrong.
          // (A refusal with no code is not ours: a proxy's own 403 or 404
          // for the whole API means the server is misrouted, not that this
          // person is unwelcome.)
          const refused =
            described.kind === "session" ||
            (described.code !== null &&
              (described.kind === "forbidden" || described.kind === "notFound" || described.kind === "rejected"));
          if (!refused) {
            // Worth a quiet second and third try when the server simply was
            // not there. Not after a timeout (they have already waited the
            // full limit) or a rate limit (asking again is the problem).
            const delay = isOutage(error) && described.kind !== "timeout" ? RETRY_DELAYS_MS[retriesUsed] : undefined;
            if (delay !== undefined) {
              retryTimer = window.setTimeout(() => check(retriesUsed + 1), delay);
              return;
            }
            // A 403 or 404 that carries none of our codes did not come from
            // the app: something in front of it answered for the whole API.
            // "You don't have permission" or "that's no longer there" would
            // be untrue here, so it is shown as what it is -- unavailable.
            const misrouted =
              described.kind === "forbidden" || described.kind === "notFound" || described.kind === "rejected";
            setProblem(
              misrouted
                ? describeError(
                    { isAxiosError: true, config: { method: "get" }, response: { status: 503, data: "" } },
                    { action: OPENING[requiredRole], role: requiredRole },
                  )
                : described,
            );
            setStatus("unreachable");
            return;
          }

          if (described.kind !== "session") {
            // Refused for a reason other than "not signed in" (an account
            // made inactive, say). lib/api.ts has already recorded the
            // reason for a plain session end; this does the same for the
            // rest, so the sign-in page can say why it is showing.
            clearSession();
            rememberSignedOut({ message: described.message });
          }
          setStatus("redirecting");
          router.replace("/login");
        });
    }

    check(0);

    return () => {
      cancelled = true;
      if (retryTimer !== undefined) window.clearTimeout(retryTimer);
    };
  }, [requiredRole, router, allowWithoutTwoFactor, allowWithoutPasswordChange, attempt]);

  const retry = useCallback(() => {
    setProblem(null);
    setStatus("loading");
    setAttempt((n) => n + 1);
  }, []);

  const confirmIdentity = useCallback(() => {
    if (!confirming) return;
    confirmTab(confirming.id);
    setConfirming(null);
    retry();
  }, [confirming, retry]);

  // The same rule as Sign Out in RoleShell: if the sign-out did not go
  // through, the person stays here and is told (SessionGate words it with
  // lib/tabConfirm.ts's signOutFailedMessage) -- never sent on to a sign-in
  // page that would suggest the account is signed out.
  const signOutOtherAccount = useCallback(async () => {
    setSigningOut(true);
    setSignOutProblem(null);
    try {
      await api.post("/auth/logout");
    } catch (error) {
      const described = describeApiError(error, "sign that account out");
      if (described.kind !== "session") {
        setSignOutProblem({ message: described.message, refused: wasRefused(described) });
        setSigningOut(false);
        return;
      }
    }
    clearSession();
    forgetTab();
    setConfirming(null);
    setStatus("redirecting");
    router.replace("/login");
  }, [router]);

  // While the "couldn't reach" screen is up, the browser saying it has a
  // connection again is as good as the person pressing Try Again.
  useEffect(() => {
    if (status !== "unreachable") return;
    window.addEventListener("online", retry);
    return () => window.removeEventListener("online", retry);
  }, [status, retry]);

  return { user, status, problem, retry, confirming, confirmIdentity, signOutOtherAccount, signingOut, signOutProblem };
}
