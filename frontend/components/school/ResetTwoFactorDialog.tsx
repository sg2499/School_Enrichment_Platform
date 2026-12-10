"use client";

/**
 * Reset Two-Factor (NEW-P3-1, Phase 4 Batch 6, 10 Dec 2026): a Super Admin,
 * for a School Admin who has lost their phone and their backup codes.
 *
 * Asked about before it is done, like Reset Password, and with one thing
 * more: the Super Admin's OWN code. A Super Admin's session alone (left
 * open, or taken) must not be enough to take over a school's admin account.
 * The reset also replaces the admin's password with a temporary one, shown
 * once, so whoever knew the old password can't set up two-factor first.
 *
 * Used from School Setup's School Admins tab and from the school's own page.
 */
import { useRef, useState } from "react";
import { AlertCircle, AlertTriangle, Check, ShieldOff } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { SecondFactorField, secondFactorReady, type SecondFactorFieldHandle } from "@/components/security/SecondFactorField";
import { api, errorMessage } from "@/lib/api";
import { RESET_TWO_FACTOR_HANDOVER_WARNING, resetTwoFactorPoints } from "@/lib/twoFactorCopy";

/** What POST /roster/people/{id}/reset-two-factor answers with. The
 *  temporary password is in this response and nowhere else. */
export interface TwoFactorReset {
  id: string;
  fullName: string;
  role: "ADMIN";
  signInWith: string | null;
  temporaryPassword: string;
}

function firstNameOf(fullName: string): string {
  return fullName.trim().split(/\s+/)[0] || fullName;
}

export function ResetTwoFactorDialog({
  target,
  onClose,
  onReset,
}: {
  target: { id: string; fullName: string } | null;
  onClose: () => void;
  onReset: (result: TwoFactorReset) => void;
}) {
  const [code, setCode] = useState("");
  const [useBackupCode, setUseBackupCode] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const busyRef = useRef(false);
  const codeRef = useRef<SecondFactorFieldHandle>(null);

  function close() {
    if (busyRef.current) return;
    setCode("");
    setUseBackupCode(false);
    setProblem(null);
    onClose();
  }

  async function reset() {
    if (!target || busyRef.current) return;
    const notReady = secondFactorReady(code, useBackupCode);
    if (notReady) {
      setProblem(notReady);
      codeRef.current?.focus();
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setProblem(null);
    try {
      const { data } = await api.post<TwoFactorReset>(`/roster/people/${target.id}/reset-two-factor`, {
        code: code.trim(),
      });
      setCode("");
      setUseBackupCode(false);
      onReset(data);
    } catch (err) {
      setProblem(errorMessage(err, `reset ${target.fullName}'s two-factor`));
      setCode("");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  return (
    <Modal
      open={Boolean(target)}
      onClose={close}
      size="sm"
      eyebrow="Reset Two-Factor"
      title={target ? target.fullName : ""}
      footer={
        <div className="ml-auto flex flex-wrap items-center gap-3">
          <Button type="button" variant="ghost" onClick={close} disabled={busy}>
            Cancel
          </Button>
          <Button
            type="button"
            onClick={() => void reset()}
            loading={busy}
            loadingLabel="Resetting"
            leadingIcon={<ShieldOff className="h-4 w-4" />}
          >
            Reset Two-Factor
          </Button>
        </div>
      }
    >
      {target ? (
        <form
          className="space-y-4"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void reset();
          }}
        >
          <p className="text-[0.9375rem] leading-relaxed text-content text-pretty">
            For an admin who has lost their phone and their backup codes. If they still have a backup code, they can
            sign in and use Move To A New Phone on their Security page instead.
          </p>
          <ul className="space-y-2 text-[0.875rem] leading-relaxed text-content-muted">
            {resetTwoFactorPoints(firstNameOf(target.fullName)).map((point) => (
              <li key={point} className="flex items-start gap-2.5">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-jade-600" aria-hidden />
                {point}
              </li>
            ))}
          </ul>
          {/* saffron-900 on saffron-50: 9.3:1. */}
          <p className="flex items-start gap-2.5 rounded-2xl border border-saffron-200 bg-saffron-50 p-3 text-[0.8125rem] font-medium leading-relaxed text-saffron-900">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
            <span>{RESET_TWO_FACTOR_HANDOVER_WARNING}</span>
          </p>
          <SecondFactorField
            ref={codeRef}
            id="resetTwoFactorCode"
            label="Your Own Code, From Your Authenticator App"
            value={code}
            onChange={(value) => {
              setCode(value);
              if (problem) setProblem(null);
            }}
            useBackupCode={useBackupCode}
            onUseBackupCodeChange={setUseBackupCode}
            disabled={busy}
            invalid={Boolean(problem)}
            describedBy={problem ? "resetTwoFactorProblem" : undefined}
          />
          {problem ? (
            <p id="resetTwoFactorProblem" role="alert" className="flex items-start gap-2 text-[0.8125rem] font-medium text-coral-700">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              {problem}
            </p>
          ) : null}
        </form>
      ) : null}
    </Modal>
  );
}
