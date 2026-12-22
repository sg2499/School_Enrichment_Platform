import { expect, test, type Page } from "@playwright/test";
import { accountsFor, expectNoRawText, signIn } from "./helpers";

const ANOTHER_TEACHER = "Another teacher has signed in to Krama in this browser since this page was opened.";

/** Opens the account menu and asks to change the password. The current
 *  password is wrong on purpose, so nothing changes whoever it is asked as:
 *  the answer says whose page the server took this to be. */
async function tryToChangePassword(page: Page, name: string) {
  await page.getByRole("button", { name }).first().click();
  await page.getByRole("menuitem", { name: "Change Password" }).click();
  await page.getByLabel("Current Password").fill("not-the-password");
  await page.getByLabel("New Password", { exact: true }).fill("Amber-Meadow-7315");
  await page.getByLabel("Confirm New Password").fill("Amber-Meadow-7315");
  await page.getByRole("button", { name: "Update Password" }).click();
}

// R6-1: two teachers, one staffroom computer. The first one's page is still
// open when the second signs in.
test("a page left open is not used as whoever signs in next, and works again once its own teacher is back", async ({
  page,
}, testInfo) => {
  const { teacher, otherTeacher } = accountsFor(testInfo);
  await signIn(page, "Teacher", teacher);
  await expect(page).toHaveURL(/\/teacher\/dashboard$/);
  await expect(page.getByRole("button", { name: teacher.name }).first()).toBeVisible();

  const second = await page.context().newPage();
  await signIn(second, "Teacher", otherTeacher);
  await expect(second.getByRole("button", { name: otherTeacher.name }).first()).toBeVisible();

  await tryToChangePassword(page, teacher.name);
  // The form repeats the reason; the banner is the one that says what to do.
  const banner = page.getByText("Keep this page open").first();
  await expect(banner).toContainText(ANOTHER_TEACHER);
  await expect(banner).toContainText("Your last change was not saved.");
  await expect(page).toHaveURL(/\/teacher\/dashboard$/);
  await expectNoRawText(page);

  // The second teacher is still signed in, on their own page.
  await second.reload();
  await expect(second.getByRole("button", { name: otherTeacher.name }).first()).toBeVisible();

  // The first teacher signs in again in a new tab: their old page carries on.
  const third = await page.context().newPage();
  await signIn(third, "Teacher", teacher);
  await expect(third.getByRole("button", { name: teacher.name }).first()).toBeVisible();
  await page.bringToFront();
  // The page asks who is signed in each time it is looked at again.
  await expect(async () => {
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect(banner).toBeHidden({ timeout: 2_000 });
  }).toPass({ timeout: 20_000 });
  // Asked again from the start: whether the menu stayed open meanwhile is
  // the browser's business. Now it is their own request, and answered so.
  const answered = page.waitForResponse((r) => r.url().endsWith("/api/auth/change-password"));
  if (await page.getByLabel("Current Password").isVisible()) {
    await page.getByRole("button", { name: "Update Password" }).click();
  } else {
    await tryToChangePassword(page, teacher.name);
  }
  expect((await answered).status()).toBe(400);
});
