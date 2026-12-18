"use client";

/**
 * Correct a person on People (A-039, NEW-P3-5; Phase 4 Batch 2, 8 Dec 2026).
 *
 * A School Admin (or the Super Admin) corrects a teacher's or student's
 * name, a student's class, section and roll number, and -- only before the
 * person has ever signed in -- their code. A School Admin's name is
 * corrected by the Super Admin. A teacher's email and mobile, which sign
 * them in, are corrected too (#290); saving a new one signs them out. The
 * dialog says, before Save, what a section move does to the child's open
 * work, that issued reports keep the old name, and what a new email or
 * mobile does. Backend: routes_roster.edit_person.
 */
import { useEffect, useState } from "react";
import { AlertCircle, Pencil } from "lucide-react";
import { api, errorMessage } from "@/lib/api";
import {
  CODE_NOTE,
  NAME_NOTE,
  codeEditable,
  codeLockedNote,
  contactNote,
  editBody,
  formOf,
  moveNote,
  placeOf,
  type EditablePerson,
  type EditForm,
  type EditResult,
} from "@/lib/personEdit";
import { OwnCodeField, useOwnCode } from "@/components/security/OwnCodeField";
import { AlertBanner } from "@/components/ui/AlertBanner";
import { Button } from "@/components/ui/Button";
import { TextField } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";

const EYEBROW: Record<EditablePerson["role"], string> = {
  ADMIN: "Edit School Admin",
  TEACHER: "Edit Teacher",
  STUDENT: "Edit Student",
};

export function EditPersonDialog({
  person,
  personId,
  onClose,
  onSaved,
  isSuperAdmin = false,
}: {
  /** The person as the roster lists them, or null when the dialog is shut. */
  person: EditablePerson | null;
  personId: string | null;
  onClose: () => void;
  onSaved: (result: EditResult, name: string) => void;
  /** R4-2: a new sign-in code issues a new first password, so a Super Admin gives their own code. */
  isSuperAdmin?: boolean;
}) {
  const [form, setForm] = useState<EditForm | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const changingCode = Boolean(person && form && "code" in (editBody(person, form) ?? {}));
  const ownCode = useOwnCode(isSuperAdmin && changingCode);
  const { setValue: setOwnValue, setUseBackupCode: setOwnBackup } = ownCode;

  useEffect(() => {
    setForm(person ? formOf(person) : null);
    setError(null);
    setOwnValue("");
    setOwnBackup(false);
  }, [person, setOwnValue, setOwnBackup]);

  if (!person || !form || !personId) return null;

  const body = editBody(person, form);
  const isStudent = person.role === "STUDENT";
  const from = placeOf(person.className, person.section);
  const to = placeOf(form.className, form.section);
  const moving = isStudent && body !== null && ("className" in body || "section" in body) && from !== to;
  const renaming = body !== null && "fullName" in body;
  const recontacting = body !== null && ("email" in body || "mobile" in body);
  // A refusal is about what was sent; once a field changes it no longer
  // describes the form, so it goes (seen live, 8 Dec 2026).
  const set = (key: keyof EditForm) => (event: React.ChangeEvent<HTMLInputElement>) => {
    setForm({ ...form, [key]: event.target.value });
    setError(null);
  };

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!body || saving || !personId) return;
    const notReady = ownCode.check();
    if (notReady) {
      setError(notReady);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const own = ownCode.payload();
      const { data } = await api.patch<EditResult>(`/roster/people/${personId}`, own === undefined ? body : { ...body, ownCode: own });
      ownCode.reset();
      onSaved(data, (form?.fullName ?? "").split(/\s+/).filter(Boolean).join(" ") || person!.fullName);
    } catch (err) {
      setError(errorMessage(err, `save ${person!.fullName}'s details`));
      ownCode.clear();
    } finally {
      setSaving(false);
    }
  }

  function close() {
    if (!saving) onClose();
  }

  return (
    <Modal
      open
      onClose={close}
      size="lg"
      eyebrow={EYEBROW[person.role]}
      title={person.fullName}
      footer={
        <div className="ml-auto flex flex-wrap items-center gap-3">
          <Button type="button" variant="ghost" onClick={close} disabled={saving}>
            Cancel
          </Button>
          <Button
            type="submit"
            form="edit-person-form"
            loading={saving}
            loadingLabel="Saving"
            disabled={!body}
            leadingIcon={<Pencil className="h-4 w-4" />}
          >
            Save Changes
          </Button>
        </div>
      }
    >
      <form id="edit-person-form" className="space-y-4" onSubmit={save}>
        <TextField label="Full Name" value={form.fullName} onChange={set("fullName")} disabled={saving} maxLength={150} required />
        {isStudent ? (
          <div className="grid gap-4 sm:grid-cols-3">
            <TextField label="Class" value={form.className} onChange={set("className")} disabled={saving} hint="Like 5" />
            <TextField label="Section" value={form.section} onChange={set("section")} disabled={saving} hint="Like A" />
            <TextField label="Roll Number" value={form.rollNumber} onChange={set("rollNumber")} disabled={saving} hint="In the section" />
          </div>
        ) : null}
        {person.role !== "ADMIN" ? (
          codeEditable(person) ? (
            <div className="space-y-1.5">
              <TextField
                label={person.role === "STUDENT" ? "Student Code" : "Teacher Code"}
                value={form.code}
                onChange={set("code")}
                disabled={saving}
                hint="Until their first sign-in"
                autoComplete="off"
              />
              <p className="text-[0.8125rem] leading-relaxed text-content-muted">{CODE_NOTE}</p>
            </div>
          ) : (
            <p className="text-[0.8125rem] leading-relaxed text-content-muted">{codeLockedNote(person.code)}</p>
          )
        ) : null}
        {person.role === "TEACHER" ? (
          <div className="grid gap-4 sm:grid-cols-2">
            <TextField
              label="Email"
              value={form.email}
              onChange={set("email")}
              disabled={saving}
              maxLength={150}
              inputMode="email"
              autoComplete="off"
              spellCheck={false}
              hint="Leave blank to remove"
            />
            <TextField
              label="Mobile"
              value={form.mobile}
              onChange={set("mobile")}
              disabled={saving}
              maxLength={20}
              inputMode="tel"
              autoComplete="off"
              hint="10 digits; leave blank to remove"
            />
          </div>
        ) : null}
        {recontacting ? <AlertBanner tone="info" message={contactNote(person.fullName)} /> : null}
        {moving ? <AlertBanner tone="info" message={moveNote(person.fullName, from, to)} /> : null}
        {renaming ? <AlertBanner tone="info" message={NAME_NOTE} /> : null}
        <OwnCodeField
          id="editOwnCode"
          ownCode={ownCode}
          issues="change gives a new first password"
          disabled={saving}
          invalid={Boolean(error)}
          describedBy={error ? "editPersonProblem" : undefined}
        />
        {error ? (
          <p id="editPersonProblem" role="alert" className="flex items-start gap-2 text-[0.8125rem] font-medium text-coral-700">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
            {error}
          </p>
        ) : null}
      </form>
    </Modal>
  );
}
