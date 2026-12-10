"use client";

import { forwardRef, useImperativeHandle, useRef } from "react";
import { KeyRound, Smartphone } from "lucide-react";
import { CodeInput, type CodeInputHandle } from "@/components/ui/CodeInput";
import { TextField } from "@/components/ui/Field";

/**
 * "Prove it's you" while already signed in (NEW-P3-1, 10 Dec 2026): the six
 * boxes for an authenticator code, or one field for a backup code, with the
 * same switch the sign-in page offers. Used by Move To A New Phone,
 * Regenerate Backup Codes and a Super Admin's Reset Two-Factor.
 *
 * The six boxes do not submit on their own here: each of these forms has a
 * password or a decision beside the code, and a sixth digit must not send a
 * half-filled form.
 */
export interface SecondFactorFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  useBackupCode: boolean;
  onUseBackupCodeChange: (useBackupCode: boolean) => void;
  disabled?: boolean;
  invalid?: boolean;
  describedBy?: string;
  /** Hide the switch where a backup code is not the right thing to offer. */
  allowBackupCode?: boolean;
}

export interface SecondFactorFieldHandle {
  focus: () => void;
}

export const SecondFactorField = forwardRef<SecondFactorFieldHandle, SecondFactorFieldProps>(function SecondFactorField(
  { id, label, value, onChange, useBackupCode, onUseBackupCodeChange, disabled, invalid, describedBy, allowBackupCode = true },
  ref,
) {
  const codeRef = useRef<CodeInputHandle>(null);
  const backupRef = useRef<HTMLInputElement>(null);
  useImperativeHandle(ref, () => ({
    focus: () => (useBackupCode ? backupRef.current?.focus() : codeRef.current?.focus()),
  }));

  return (
    <div className="space-y-2">
      {useBackupCode ? (
        <TextField
          ref={backupRef}
          id={`${id}Backup`}
          name={`${id}Backup`}
          label="Backup Code"
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          placeholder="xxxxxxxx-xxxx"
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
          aria-invalid={invalid ? true : undefined}
          aria-describedby={describedBy}
          icon={<KeyRound className="h-[1.05rem] w-[1.05rem]" aria-hidden />}
          className="font-semibold tracking-[0.08em] placeholder:font-normal placeholder:tracking-normal"
        />
      ) : (
        <CodeInput
          ref={codeRef}
          id={id}
          name={id}
          label={label}
          value={value}
          onChange={onChange}
          disabled={disabled}
          invalid={invalid}
          aria-describedby={describedBy}
          className="max-w-sm"
        />
      )}
      {allowBackupCode ? (
        <button
          type="button"
          disabled={disabled}
          onClick={() => {
            onChange("");
            onUseBackupCodeChange(!useBackupCode);
          }}
          className="inline-flex items-center gap-2 rounded-2xl py-1 text-[0.8125rem] font-semibold text-content-brand transition hover:text-brand-900 disabled:pointer-events-none disabled:opacity-60"
        >
          {useBackupCode ? (
            <Smartphone className="h-3.5 w-3.5" aria-hidden />
          ) : (
            <KeyRound className="h-3.5 w-3.5" aria-hidden />
          )}
          {useBackupCode ? "Use your authenticator app" : "Use a backup code instead"}
        </button>
      ) : null}
    </div>
  );
});

export { secondFactorReady } from "@/lib/twoFactorCopy";
