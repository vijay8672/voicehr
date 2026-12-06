import { expect, test } from "@playwright/test";

test("login page loads with demo users", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /HR by voice/i })).toBeVisible();
  await expect(page.getByText("Sign in with your HRMS account")).toBeVisible();
  await expect(page.getByRole("button", { name: /Priya Reddy/ })).toBeVisible();
});

test("employee page via demo login", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /Priya Reddy/ }).click();
  await page.waitForURL("**/voice");
  await expect(page.getByRole("button", { name: "Start voice session" })).toBeVisible();
  await expect(page.getByText("Action timeline")).toBeVisible();
  await expect(page.getByText("Casual Leave").first()).toBeVisible();
});

test("manager page shows approvals", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /Anil Sharma/ }).click();
  await page.waitForURL("**/manager");
  await expect(page.getByRole("heading", { name: "Pending approvals" })).toBeVisible();
  await expect(page.getByText("Suresh Yadav")).toBeVisible();
});

test("demo split view holds employee and manager sessions", async ({ page }) => {
  await page.goto("/demo");
  await page.getByRole("button", { name: "Priya Reddy" }).click();
  await page.getByRole("button", { name: "Anil Sharma" }).click();
  await expect(page.getByRole("region", { name: "Employee" }).getByRole("button", { name: "Start voice session" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Manager" }).getByRole("heading", { name: "Pending approvals" })).toBeVisible();
  await expect(page.getByText("Time to first audio p50")).toBeVisible();
});

test("unauthenticated voice page redirects to login", async ({ page }) => {
  await page.goto("/voice");
  await page.waitForURL((u) => u.pathname === "/");
});

test("privacy notice comes before the microphone, once per notice version", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /Priya Reddy/ }).click();
  await page.waitForURL("**/voice");
  await page.getByRole("button", { name: "Start voice session" }).click();
  const notice = page.getByRole("dialog");
  await expect(notice).toContainText("AI సహాయకుడితో"); // opens in Priya's preferred language, Telugu
  await notice.getByRole("button", { name: "English" }).click();
  await expect(notice).toContainText("AI assistant");
  await notice.getByRole("button", { name: "Close" }).click();
  await expect(notice).toBeHidden();
  await expect(page.getByRole("button", { name: "Start voice session" })).toBeVisible(); // mic never opened
});

test("privacy page lists what is used and offers data download", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /Priya Reddy/ }).click();
  await page.waitForURL("**/voice");
  await page.goto("/privacy");
  await expect(page.getByRole("heading", { name: "How VoiceHR uses your data" })).toBeVisible();
  await expect(page.getByText("Your voice (audio)")).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download my data" }).click();
  expect((await download).suggestedFilename()).toBe("voicehr-my-data.json");
});
