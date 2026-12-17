import { expect, test, type Page } from "@playwright/test";
import { accountsFor, expectNoRawText, signIn } from "./helpers";

/** Resolves once the page has stored this question's answer on the server. */
function answerSaved(page: Page) {
  return page.waitForResponse(
    (r) => r.request().method() === "PUT" && /\/api\/learning\/attempts\/[^/]+\/answers/.test(r.url()) && r.ok(),
  );
}

test("a student starts a practice set, their answers survive a reload, and they submit it", async ({ page }, testInfo) => {
  const { student, practiceTitle } = accountsFor(testInfo);
  await signIn(page, "Student", student);
  await expect(page).toHaveURL(/\/student\/dashboard$/);

  await page.goto("/student/practice");
  await expect(page.getByText(practiceTitle).first()).toBeVisible();
  await page.getByRole("link", { name: "Start", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: practiceTitle })).toBeVisible();

  const written = `No, she is not right: 3,50,000 has 5 ten-thousands (${testInfo.project.name}).`;
  const boxes = page.getByRole("textbox", { name: "Type your answer" });

  let saved = answerSaved(page);
  await page.getByRole("radio", { name: "54,678" }).check();
  await saved;
  saved = answerSaved(page);
  await boxes.nth(0).fill("99250");
  await saved;
  saved = answerSaved(page);
  await boxes.nth(1).fill(written);
  await saved;
  await expect(page.getByText("3 of 3 answered").first()).toBeVisible();

  // Saved means saved: a reload brings every answer back.
  await page.reload();
  await expect(page.getByRole("radio", { name: "54,678" })).toBeChecked();
  await expect(boxes.nth(0)).toHaveValue("99250");
  await expect(boxes.nth(1)).toHaveValue(written);

  await page.getByRole("button", { name: "Submit Practice" }).click();
  const confirm = page.getByRole("dialog", { name: "Submit Your Practice?" });
  await expect(confirm).toBeVisible();
  await confirm.getByRole("button", { name: "Submit Practice" }).click();

  await expect(page).toHaveURL(/view=result/);
  await expect(page.getByText("Your written answers are waiting for your teacher's marks").first()).toBeVisible();
  await expect(page.getByText(written).first()).toBeVisible();
  await expectNoRawText(page);
});
