/**
 * Manual UI audit against a running stack (BASE_URL). Not part of the smoke suite:
 *   BASE_URL=https://... OUT=<folder> npx playwright test tests/audit.manual.ts --reporter=list
 * Writes screenshots and prints layout problems (page scroll jumps, overflow, mic out of view, console errors).
 */
import { expect, test, type Page } from "@playwright/test";

const OUT = process.env.OUT || "test-results/audit";
const problems: string[] = [];

function watchConsole(page: Page, where: string) {
  page.on("console", (m) => {
    if (m.type() === "error") problems.push(`${where}: console error: ${m.text().slice(0, 160)}`);
  });
  page.on("pageerror", (e) => problems.push(`${where}: page error: ${e.message.slice(0, 160)}`));
}

async function overflowX(page: Page, where: string) {
  const w = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  if (w > 1) problems.push(`${where}: page is ${w}px wider than the screen (sideways scroll)`);
}

test.afterAll(() => {
  console.log(`\n==== ${problems.length} problem(s)`);
  for (const p of problems) console.log(" - " + p);
});

for (const vp of [
  { name: "desktop", width: 1440, height: 900 },
  { name: "mobile", width: 390, height: 844 },
]) {
  test(`pages render (${vp.name})`, async ({ page }) => {
    await page.setViewportSize(vp);
    watchConsole(page, vp.name);
    for (const path of ["/", "/privacy", "/demo"]) {
      await page.goto(path);
      await page.waitForLoadState("networkidle");
      await overflowX(page, `${vp.name} ${path}`);
      await page.screenshot({ path: `${OUT}/${vp.name}${path.replace(/\//g, "_") || "_home"}.png`, fullPage: true });
    }
  });
}

test("demo conversation keeps the page still and the mic in view", async ({ page }) => {
  test.setTimeout(150_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  watchConsole(page, "demo-talk");
  await page.goto("/demo");
  await page.getByRole("button", { name: /Priya Reddy/ }).click();
  await page.getByRole("button", { name: /Anil Sharma/ }).click();
  await page.getByRole("button", { name: "Reset demo data" }).waitFor();
  page.once("dialog", (d) => void d.accept());
  await page.getByRole("button", { name: "Reset demo data" }).click();
  await expect(page.getByText("Demo data reset.")).toBeVisible();

  const emp = page.getByRole("region", { name: "Employee" });
  await emp.getByRole("button", { name: "Start voice session" }).click();
  const notice = page.getByRole("dialog");
  if (await notice.isVisible().catch(() => false)) {
    await notice.getByRole("button", { name: "English" }).click().catch(() => undefined);
    await notice.getByRole("button", { name: "Start talking" }).click();
  }
  const box = emp.getByLabel("Type a message");
  await expect(box).toBeEnabled({ timeout: 30_000 });
  const metricsBefore = await page.locator("main .font-mono").first().textContent();

  const y0 = await page.evaluate(() => window.scrollY);
  for (const say of ["Naaku Monday ki casual leave kavali", "Yes, go ahead", "Naa leave balance entha?"]) {
    await box.fill(say);
    await box.press("Enter");
    await page.waitForTimeout(9_000);
  }
  const y1 = await page.evaluate(() => window.scrollY);
  if (Math.abs(y1 - y0) > 5) problems.push(`demo: page scrolled by ${y1 - y0}px while talking`);
  const mic = emp.getByRole("button", { name: /voice session/i });
  const inView = await mic.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return r.top >= 0 && r.bottom <= window.innerHeight;
  });
  if (!inView) problems.push("demo: the mic button is out of view after talking");
  const metricsAfter = await page.locator("main .font-mono").first().textContent();
  console.log(`metrics first cell: before=${metricsBefore} after=${metricsAfter}`);
  await page.screenshot({ path: `${OUT}/demo_after_talk.png` });
  await page.screenshot({ path: `${OUT}/demo_after_talk_full.png`, fullPage: true });
  const transcript = await emp.getByRole("log").innerText();
  console.log("---- transcript ----\n" + transcript);
});
