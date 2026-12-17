import { expect, test } from "@playwright/test";
import { accountsFor, expectNoRawText, signIn } from "./helpers";

test("a teacher opens a submitted attempt and sees the child's written answer, ready to mark", async ({ page }, testInfo) => {
  const { teacher, submitted } = accountsFor(testInfo);
  await signIn(page, "Teacher", teacher);
  await expect(page).toHaveURL(/\/teacher\/dashboard$/);

  await page.goto(`/teacher/tracker/attempts/${submitted.attemptId}`);
  await expect(page.getByRole("heading", { level: 1, name: `${submitted.name} · Attempt 1` })).toBeVisible();
  await expect(page.getByText(submitted.writtenAnswer!).first()).toBeVisible();
  await expect(page.getByText("Needs Your Mark", { exact: false }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Save Marks" })).toBeVisible();
  await expectNoRawText(page);
});
