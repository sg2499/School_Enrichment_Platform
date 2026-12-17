import { expect, test } from "@playwright/test";
import { accountsFor, expectNoRawText, signIn } from "./helpers";

// The four ways in, each landing on its own dashboard, with the person's own
// name on their account menu.

test("a student signs in and reaches their dashboard", async ({ page }, testInfo) => {
  const { student } = accountsFor(testInfo);
  await signIn(page, "Student", student);
  await expect(page).toHaveURL(/\/student\/dashboard$/);
  await expect(page.getByRole("button", { name: student.name }).first()).toBeVisible();
  await expect(page.getByRole("link", { name: "Daily Practice" }).first()).toBeVisible();
  await expectNoRawText(page);
});

test("a teacher signs in and reaches their dashboard", async ({ page }, testInfo) => {
  const { teacher } = accountsFor(testInfo);
  await signIn(page, "Teacher", teacher);
  await expect(page).toHaveURL(/\/teacher\/dashboard$/);
  await expect(page.getByRole("button", { name: teacher.name }).first()).toBeVisible();
  await expectNoRawText(page);
});

test("a school admin signs in with a two-factor code and reaches their dashboard", async ({ page }, testInfo) => {
  const { admin } = accountsFor(testInfo);
  await signIn(page, "Admin", admin);
  await expect(page).toHaveURL(/\/admin\/dashboard$/);
  await expect(page.getByRole("button", { name: admin.name }).first()).toBeVisible();
  await expectNoRawText(page);
});

test("a super admin signs in with a two-factor code and reaches their dashboard", async ({ page }, testInfo) => {
  const { superAdmin } = accountsFor(testInfo);
  await signIn(page, "Admin", superAdmin);
  await expect(page).toHaveURL(/\/admin\/dashboard$/);
  await expect(page.getByRole("button", { name: superAdmin.name }).first()).toBeVisible();
  await expectNoRawText(page);
});
