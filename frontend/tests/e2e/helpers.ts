import { createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { expect, type Page, type TestInfo } from "@playwright/test";

/** One throw-away account, as backend/scripts/seed_e2e.py writes it. */
export interface Account {
  identifier: string;
  password: string;
  name: string;
  totpSecret?: string;
  attemptId?: string;
  writtenAnswer?: string;
}

export interface ProjectAccounts {
  student: Account;
  submitted: Account;
  teacher: Account;
  otherTeacher: Account;
  admin: Account;
  superAdmin: Account;
  practiceTitle: string;
}

/** The accounts the seed made for this browser (each browser has its own). */
export function accountsFor(testInfo: TestInfo): ProjectAccounts {
  const file = process.env.E2E_ACCOUNTS_FILE;
  if (!file) throw new Error("E2E_ACCOUNTS_FILE is not set: run backend/scripts/seed_e2e.py first and point this at its file.");
  const all = JSON.parse(readFileSync(file, "utf8")) as { projects: Record<string, ProjectAccounts> };
  const mine = all.projects[testInfo.project.name];
  if (!mine) throw new Error(`The seed made no accounts for the "${testInfo.project.name}" project.`);
  return mine;
}

function base32(secret: string): Buffer {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = "";
  for (const ch of secret.replace(/=+$/, "").toUpperCase()) {
    const v = alphabet.indexOf(ch);
    if (v < 0) throw new Error("A two-factor secret holds a character that is not base32.");
    bits += v.toString(2).padStart(5, "0");
  }
  const bytes: number[] = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) bytes.push(parseInt(bits.slice(i, i + 8), 2));
  return Buffer.from(bytes);
}

/** RFC 6238: the six-digit code for one 30-second step. */
export function totpAt(secret: string, step: number): string {
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(step));
  const mac = createHmac("sha1", base32(secret)).update(counter).digest();
  const offset = mac[mac.length - 1] & 0x0f;
  const value = (mac.readUInt32BE(offset) & 0x7fffffff) % 1_000_000;
  return String(value).padStart(6, "0");
}

// The server accepts each 30-second code once per account (a second sign-in
// in the same step is refused as a replay), so a step already used here is
// waited out rather than sent twice.
const usedStep = new Map<string, number>();

async function freshCode(secret: string): Promise<string> {
  let step = Math.floor(Date.now() / 30_000);
  // Too close to the end of a step, the code could expire on its way.
  if (Date.now() % 30_000 > 27_000 || usedStep.get(secret) === step) {
    await new Promise((resolve) => setTimeout(resolve, 30_000 - (Date.now() % 30_000) + 250));
    step = Math.floor(Date.now() / 30_000);
  }
  usedStep.set(secret, step);
  return totpAt(secret, step);
}

export type Way = "Student" | "Teacher" | "Admin";

/** Signs in through the sign-in page the way a person does, including the two-factor code for an admin. */
export async function signIn(page: Page, way: Way, account: Account): Promise<void> {
  await page.goto("/login");
  // The card is drawn by the server and answers only once the page's script
  // has taken over; a press before that would be lost.
  await page.locator('main[data-stage="ready"]').waitFor({ state: "attached" });
  const choice = page.getByRole("radio", { name: way, exact: true });
  await choice.click();
  await expect(choice).toBeChecked();
  await page.locator("#identifier").fill(account.identifier);
  await page.locator("#password").fill(account.password);
  await page.getByRole("button", { name: "Sign In", exact: true }).click();
  if (account.totpSecret) {
    const box = page.getByLabel("Authentication Code");
    await expect(box).toBeVisible();
    // Six digits send themselves.
    await box.fill(await freshCode(account.totpSecret));
  }
}

/**
 * Words that must never reach a person: the generic failure, a raw request
 * error, a server code. Kept short and exact, so ordinary page text can't
 * trip it.
 */
const RAW_TEXT = [
  "Something went wrong on our side",
  "Request failed with status code",
  "Network Error",
  "Internal Server Error",
  "[object Object]",
  "SIGN_IN_BUSY",
  "SERVER_BUSY",
];

export async function expectNoRawText(page: Page): Promise<void> {
  const text = await page.locator("body").innerText();
  for (const phrase of RAW_TEXT) expect(text, `"${phrase}" is on the screen`).not.toContain(phrase);
}
