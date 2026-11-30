import { expect, test, type Page } from "@playwright/test";

test.use({
  baseURL: process.env.AGENTOS_TEST_URL ?? "http://127.0.0.1:8080",
  channel: process.env.AGENTOS_BROWSER_CHANNEL,
});

async function connect(page: Page, token: string) {
  await page.goto("/");
  await page.getByLabel("Tenant ID").fill(process.env.AGENTOS_TEST_TENANT!);
  await page.getByLabel("Access token").fill(token);
  await page.getByRole("button", { name: "Connect workspace" }).click();
}

test("set a monthly budget, pass an alert, stop at the limit and remove it", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_ADMIN, "Needs a tenant administrator in the disposable stack.");
  test.setTimeout(90000);
  const admin = process.env.AGENTOS_TEST_ADMIN!;
  // The API checks left this month with priced usage from the fixture model.
  const status = await page.request.get(`/v1/tenants/${process.env.AGENTOS_TEST_TENANT}/budget`, {
    headers: { Authorization: "Bearer " + admin },
  });
  const spent = Number((await status.json()).spent_usd);
  expect(spent).toBeGreaterThan(0);
  const limit = (factor: number) => (spent * factor).toFixed(6);
  // An alert names its limit as the dashboard writes money. The API checks left alerts of their own.
  const shown = (amount: string) =>
    Number(amount).toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 8 });

  await connect(page, admin);
  const nav = page.getByRole("navigation", { name: "Workspace" });
  await nav.getByRole("link", { name: "Usage & analytics" }).click();
  const panel = page.getByRole("region", { name: /^Spending in / });
  await expect(panel).toContainText("priced model usage, UTC month to date");
  await expect(panel.getByRole("meter")).toHaveCount(0);

  async function save(amount: string, thresholds: number[], stop: boolean) {
    await panel.getByRole("button", { name: /^(Set a|Change) budget$/ }).click();
    const form = panel.getByRole("form", { name: "Monthly budget" });
    await form.getByLabel("Monthly limit (USD)").fill(amount);
    for (const p of [50, 75, 80, 90]) await form.getByLabel(p + "%", { exact: true }).setChecked(thresholds.includes(p));
    await form.getByLabel(stop ? "Alert and stop real-model spending" : "Only alert").check();
    await form.getByRole("button", { name: "Save budget" }).click();
    await expect(form).toHaveCount(0);
  }

  // Well within the limit.
  await save(limit(4), [50, 80], false);
  const meter = panel.getByRole("meter", { name: /^Spending in / });
  await expect(meter).toHaveAttribute("aria-valuetext", /\(25%\)$/);
  await expect(panel).toContainText("Within budget");
  await expect(panel.getByRole("definition").filter({ hasText: "50%, 80%, the limit" })).toBeVisible();
  await expect(panel.getByRole("group", { name: "Spending accumulated this month" })).toBeVisible();
  await panel.getByText("Show as table").click();
  const today = new Date().toISOString().slice(0, 10);
  await expect(panel.getByRole("row").filter({ hasText: today })).toBeVisible();

  // Past the first alert, which is listed for the month.
  await save(limit(1.5), [50, 80], false);
  await expect(panel).toContainText("Past the 50% alert");
  const alert = (text: string, amount: string) =>
    panel.getByRole("listitem").filter({ hasText: text }).filter({ hasText: "of " + shown(amount) });
  await expect(alert("50% reached", limit(1.5))).toBeVisible();

  // At the limit, a stopping budget refuses real-model runs, and every page says so.
  await save(limit(0.9), [80], true);
  await expect(panel).toContainText("Limit reached: real-model runs stopped");
  await expect(alert("Limit reached", limit(0.9))).toBeVisible();
  const banner = page.getByRole("alert").filter({ hasText: "The workspace's monthly budget is used up." });
  await expect(banner).toBeVisible();
  // On a phone nothing scrolls sideways once the chart has measured its narrower plot.
  await page.setViewportSize({ width: 375, height: 812 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.setViewportSize({ width: 1280, height: 900 });

  await nav.getByRole("link", { name: "Overview" }).click();
  await expect(banner).toBeVisible();
  const line = page.locator(".budget-line");
  await expect(line).toContainText("Limit reached: real-model runs stopped");
  await expect(line.getByRole("meter")).toBeVisible();

  // Webhooks can subscribe to budget alerts.
  await nav.getByRole("link", { name: "Webhooks" }).click();
  await page.getByRole("button", { name: "Add webhook" }).click();
  const budgetEvents = page.getByRole("form", { name: "Add a webhook" }).getByRole("group", { name: "Workspace budget" });
  await expect(budgetEvents.getByLabel("Budget alert reached")).not.toBeChecked();
  await expect(budgetEvents.getByLabel("Budget limit reached")).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();

  // Removing the budget ends the refusals.
  await nav.getByRole("link", { name: "Usage & analytics" }).click();
  await panel.getByRole("button", { name: "Remove the budget" }).click();
  await panel.getByRole("group", { name: "Remove the budget" }).getByRole("button", { name: "Remove" }).click();
  await expect(panel.getByRole("button", { name: "Set a budget" })).toBeVisible();
  await expect(banner).toHaveCount(0);
  await page.getByRole("button", { name: "Disconnect" }).click();

  // Every member sees spending. Only administrators change the budget.
  if (process.env.AGENTOS_TEST_VIEWER) {
    await connect(page, process.env.AGENTOS_TEST_VIEWER);
    await nav.getByRole("link", { name: "Usage & analytics" }).click();
    await expect(panel).toContainText("A tenant administrator can set a monthly limit");
    await expect(panel.getByRole("button", { name: /budget/i })).toHaveCount(0);
    await page.getByRole("button", { name: "Disconnect" }).click();
  }
});
