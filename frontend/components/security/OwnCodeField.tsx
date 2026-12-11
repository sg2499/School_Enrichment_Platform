"use client";

/**
 * A Super Admin's own code, asked wherever their request issues a password
 * (R4-2, 11 Dec 2026): Reset Password, Add a person, Add School, the School
 * Setup import, New Slips, and a sign-in code change. The same six boxes and
 * backup-code switch as Reset Two-Factor (SecondFactorField), with one line
 * saying why. A School Admin never sees it: every caller renders it only for
 * a Super Admin, and the server asks only a Super Admin.
 *
 * useOwnCode() holds the box's state; ownCode.check() gives the sentence for
 * a box not filled in yet (null when ready), and ownCode.payload() what to
 * send: the trimmed code, or undefined when it isn't asked.
 */
import { useRef, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { SecondFactorField, type SecondFactorFieldHandle } from "@/components/security/SecondFactorField";
import { OWN_CODE_LABEL, ownCodeReason, secondFactorReady } from "@/lib/twoFactorCopy";

export function useOwnCode(asked: boolean) {
  const [value, setValue] = useState("");
  const [useBackupCode, setUseBackupCode] = useState(false);
  const ref = useRef<SecondFactorFieldHandle>(null);
  return {
    asked,
    value,
    setValue,
    useBackupCode,
    setUseBackupCode,
    ref,
    /** The sentence for a box not ready yet, focusing it; null when ready or not asked. */
    check(): string | null {
      if (!asked) return null;
      const missing = secondFactorReady(value, useBackupCode);
      if (missing) ref.current?.focus();
      return missing;
    },
    payload(): string | undefined {
      return asked ? value.trim() : undefined;
    },
    /** After any answer: a code is taken once, so the box is emptied. */
    clear() {
      setValue("");
    },
    reset() {
      setValue("");
      setUseBackupCode(false);
    },
  };
}

export type OwnCode = ReturnType<typeof useOwnCode>;

export function OwnCodeField({
  id,
  ownCode,
  issues,
  disabled,
  invalid,
  describedBy,
}: {
  id: string;
  ownCode: OwnCode;
  /** What the action issues, to finish "This …, so it needs your own code too." */
  issues: string;
  disabled?: boolean;
  invalid?: boolean;
  describedBy?: string;
}) {
  if (!ownCode.asked) return null;
  return (
    <div className="space-y-3 rounded-2xl border border-line bg-surface-muted/50 p-4">
      <p className="flex items-start gap-2.5 text-[0.8125rem] leading-relaxed text-content-muted">
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-content-brand" aria-hidden />
        <span>{ownCodeReason(issues)}</span>
      </p>
      <SecondFactorField
        ref={ownCode.ref}
        id={id}
        label={OWN_CODE_LABEL}
        value={ownCode.value}
        onChange={ownCode.setValue}
        useBackupCode={ownCode.useBackupCode}
        onUseBackupCodeChange={ownCode.setUseBackupCode}
        disabled={disabled}
        invalid={invalid}
        describedBy={describedBy}
      />
    </div>
  );
}
