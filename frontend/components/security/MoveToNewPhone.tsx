"use client";

/**
 * Move To A New Phone (NEW-P3-1, Phase 4 Batch 6, 10 Dec 2026).
 *
 * Two-factor is mandatory for admins and can't be turned off, and setting it
 * up again while it is on is refused (A-015). So an admin with a new phone
 * could sign in with a backup code but never move the authenticator entry
 * over. This is that move, in three steps, the same three a first set-up
 * has:
 *   1. Prove it's you: the password and a code from the current phone, or
 *      a backup code.
 *   2. Scan the new QR code on the new phone and confirm one code from it.
 *   3. Save the new backup codes (the old ones stop working).
 * Every other device is signed out at step 2; this one stays signed in.
 */
import { useEffect, useRef, useState } from "react";
import { AlertCircle, ArrowRight, KeyRound, Smartphone } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { CodeInput, type CodeInputHandle } from "@/components/ui/CodeInput";
import { TextField } from "@/components/ui/Field";
import { BackupCodesPanel } from "@/components/security/BackupCodesPanel";
import { SecondFactorField, secondFactorReady, type SecondFactorFieldHandle } from "@/components/security/SecondFactorField";
import { api, describeApiError } from "@/lib/api";
import { NO_CODE_LEFT, type AdminTier } from "@/lib/twoFactorCopy";

type Stage = "verify" | "scan" | "codes";

interface MoveStart {
  moveToken: string;
  secret: string;
  qrCodeDataUrl: string;
  backupCodesLeft: number;
}

function Problem({ id, children }: { id: string; children: React.ReactNode }) {
  return (
    <p id={id} role="alert" className="flex items-start gap-2 text-[0.8125rem] font-medium text-coral-700 animate-fade-in">
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      {children}
    </p>
  );
}

export function MoveToNewPhone({ tier, onCancel, onDone }: { tier: AdminTier; onCancel: () => void; onDone: () => void }) {
  const [stage, setStage] = useState<Stage>("verify");
  const [password, setPassword] = useState("");
  const [proof, setProof] = useState("");
  const [useBackupCode, setUseBackupCode] = useState(false);
  const [started, setStarted] = useState<MoveStart | null>(null);
  const [newCode, setNewCode] = useState("");
  const [codes, setCodes] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const busyRef = useRef(false);
  const proofRef = useRef<SecondFactorFieldHandle>(null);
  const newCodeRef = useRef<CodeInputHandle>(null);

  useEffect(() => {
    if (stage === "scan") newCodeRef.current?.focus();
  }, [stage]);

  async function start(event: React.FormEvent) {
    event.preventDefault();
    if (busyRef.current) return;
    if (!password) {
      setProblem("Enter your password.");
      return;
    }
    const notReady = secondFactorReady(proof, useBackupCode);
    if (notReady) {
      setProblem(notReady);
      proofRef.current?.focus();
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setProblem(null);
    try {
      const { data } = await api.post<MoveStart>("/auth/2fa/move/start", { password, code: proof.trim() });
      setStarted(data);
      setPassword("");
      setProof("");
      setNewCode("");
      setStage("scan");
    } catch (err) {
      setProblem(describeApiError(err, "start moving two-factor to a new phone").message);
      // A refused code is spent or wrong either way: the box empties for the next one.
      setProof("");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function confirm(code: string) {
    if (busyRef.current || !started) return;
    if (code.length < 6) {
      setProblem("Enter all six digits of the code your new phone is showing.");
      newCodeRef.current?.focus();
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setProblem(null);
    try {
      const { data } = await api.post<{ backupCodes: string[] }>("/auth/2fa/move/confirm", {
        moveToken: started.moveToken,
        code,
      });
      setCodes(data.backupCodes);
      setStarted(null);
      setStage("codes");
    } catch (err) {
      const described = describeApiError(err, "move two-factor to your new phone");
      setProblem(described.message);
      setNewCode("");
      if (described.code === "MOVE_EXPIRED") {
        // The ticket is over (ten minutes, or a newer start): back to step one,
        // with the sentence that says why.
        setStarted(null);
        setStage("verify");
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  if (stage === "codes") {
    return (
      <div className="space-y-4 animate-fade-in">
        <p className="text-[0.875rem] font-semibold leading-relaxed text-content">
          Two-factor now uses your new phone. Codes from the old phone no longer work, and every other device has
          been signed out.
        </p>
        <BackupCodesPanel codes={codes} onDone={onDone} />
      </div>
    );
  }

  if (stage === "scan" && started) {
    return (
      <form
        method="post"
        onSubmit={(event) => {
          event.preventDefault();
          void confirm(newCode);
        }}
        className="space-y-5 rounded-2xl border border-line p-4 animate-fade-in"
        noValidate
      >
        <p className="text-[0.8125rem] leading-relaxed text-content-muted">
          On your new phone, add Krama to your authenticator app with this QR code. Your old phone keeps working
          until you confirm.
        </p>
        <div className="flex flex-col items-start gap-5 sm:flex-row">
          {/* eslint-disable-next-line @next/next/no-img-element -- server-generated data URL, not an optimizable remote asset. */}
          <img
            src={started.qrCodeDataUrl}
            alt="Scan this QR code with the authenticator app on your new phone"
            className="h-44 w-44 shrink-0 rounded-2xl border border-line bg-white p-2 shadow-card"
          />
          <div className="min-w-0 space-y-2">
            <p className="text-[0.8125rem] font-semibold text-content">Can&rsquo;t scan it?</p>
            <p className="text-[0.8125rem] leading-relaxed text-content-muted">
              Enter this key manually in the authenticator app instead:
            </p>
            <code className="block max-w-full select-all overflow-x-auto rounded-xl bg-surface-muted px-3 py-2 font-mono text-[0.8125rem] tracking-wide text-content">
              {started.secret}
            </code>
          </div>
        </div>
        <CodeInput
          ref={newCodeRef}
          id="moveNewCode"
          name="moveNewCode"
          label="The 6-Digit Code Your New Phone Shows"
          value={newCode}
          onChange={(value) => {
            setNewCode(value);
            if (problem) setProblem(null);
          }}
          onComplete={(code) => void confirm(code)}
          disabled={busy}
          invalid={Boolean(problem)}
          aria-describedby={problem ? "moveProblem" : undefined}
          className="max-w-sm"
        />
        {problem ? <Problem id="moveProblem">{problem}</Problem> : null}
        <div className="flex flex-wrap gap-3">
          <Button type="submit" loading={busy} loadingLabel="Confirming" leadingIcon={<Smartphone className="h-4 w-4" />}>
            Confirm New Phone
          </Button>
          <Button type="button" variant="ghost" disabled={busy} onClick={onCancel}>
            Cancel
          </Button>
        </div>
      </form>
    );
  }

  return (
    <form method="post" onSubmit={start} className="max-w-md space-y-4 rounded-2xl border border-line p-4 animate-fade-in" noValidate>
      <p className="text-[0.8125rem] leading-relaxed text-content-muted">
        First, confirm it&rsquo;s you: your password, and a code from your current phone or one of your backup codes.
      </p>
      <TextField
        id="movePassword"
        name="movePassword"
        label="Password"
        type="password"
        autoComplete="current-password"
        autoFocus
        value={password}
        disabled={busy}
        onChange={(event) => {
          setPassword(event.target.value);
          if (problem) setProblem(null);
        }}
        icon={<KeyRound className="h-[1.05rem] w-[1.05rem]" aria-hidden />}
      />
      <SecondFactorField
        ref={proofRef}
        id="moveProof"
        label="Code From Your Current Phone"
        value={proof}
        onChange={(value) => {
          setProof(value);
          if (problem) setProblem(null);
        }}
        useBackupCode={useBackupCode}
        onUseBackupCodeChange={setUseBackupCode}
        disabled={busy}
        invalid={Boolean(problem)}
        describedBy={problem ? "moveProblem" : "moveNoCode"}
      />
      <p id="moveNoCode" className="text-[0.75rem] leading-relaxed text-content-subtle">
        {NO_CODE_LEFT[tier]}
      </p>
      {problem ? <Problem id="moveProblem">{problem}</Problem> : null}
      <div className="flex flex-wrap gap-3">
        <Button type="submit" loading={busy} loadingLabel="Checking" trailingIcon={<ArrowRight className="h-4 w-4" />}>
          Continue
        </Button>
        <Button type="button" variant="ghost" disabled={busy} onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
