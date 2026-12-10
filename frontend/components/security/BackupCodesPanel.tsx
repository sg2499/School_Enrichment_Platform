"use client";

import { useState } from "react";
import { AlertTriangle, Check, Copy, Download } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { PRODUCT_NAME, PRODUCT_SLUG } from "@/lib/brand";

/** Shared block for showing a freshly generated set of backup codes exactly
 * once -- used by first-time setup, "regenerate backup codes" and, since
 * NEW-P3-1, Move To A New Phone (moved here from the Security page then),
 * so the copy/download affordances only need to exist in one place. */
export function BackupCodesPanel({ codes, onDone }: { codes: string[]; onDone: () => void }) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(codes.join("\n"));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard API can be blocked (permissions, insecure context) --
      // the codes are still fully visible and selectable on screen, so
      // this is a nice-to-have, not the only way to save them.
    }
  }

  function handleDownload() {
    const blob = new Blob(
      [`${PRODUCT_NAME}: two-factor backup codes\nEach code works once. Keep this somewhere safe.\n\n${codes.join("\n")}\n`],
      { type: "text/plain" },
    );
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${PRODUCT_SLUG}-backup-codes.txt`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  }

  return (
    <div className="space-y-4">
      {/* saffron-900 on saffron-50: 9.3:1. */}
      <div className="flex items-start gap-3 rounded-2xl border border-saffron-200 bg-saffron-50 p-4">
        <AlertTriangle className="mt-0.5 h-[1.05rem] w-[1.05rem] shrink-0 text-saffron-700" aria-hidden />
        <p className="text-[0.8125rem] font-medium leading-[1.55] text-saffron-900">
          Save these now &mdash; they are shown only once. Each code signs you in one time if you lose access to your
          authenticator app.
        </p>
      </div>

      {/* Numbered, so a code read aloud or ticked off on paper can be
          referred to ("I've used number 3"). The numbers are decoration --
          copy and download carry only the codes. */}
      <ol className="grid grid-cols-1 gap-2 rounded-2xl border border-line-strong bg-surface-muted p-4 font-mono text-[0.875rem] min-[420px]:grid-cols-2">
        {codes.map((code, index) => (
          <li key={code} className="flex items-center gap-3 rounded-lg bg-surface px-3 py-2 text-content shadow-xs">
            <span aria-hidden className="w-5 text-right font-sans text-[0.6875rem] font-bold text-content-subtle tabular">
              {index + 1}
            </span>
            <span className="select-all tracking-wide">{code}</span>
          </li>
        ))}
      </ol>

      <div className="flex flex-wrap gap-3">
        <Button type="button" variant="secondary" size="sm" onClick={handleCopy} leadingIcon={copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}>
          {copied ? "Copied" : "Copy Codes"}
        </Button>
        <Button type="button" variant="secondary" size="sm" onClick={handleDownload} leadingIcon={<Download className="h-4 w-4" />}>
          Download as File
        </Button>
      </div>

      <Button type="button" fullWidth onClick={onDone}>
        I&apos;ve Saved My Backup Codes
      </Button>
    </div>
  );
}
