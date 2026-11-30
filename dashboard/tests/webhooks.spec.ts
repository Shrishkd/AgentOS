import { expect, test } from "@playwright/test";

test.use({
  baseURL: process.env.AGENTOS_TEST_URL ?? "http://127.0.0.1:8080",
  channel: process.env.AGENTOS_BROWSER_CHANNEL,
});

test("add a webhook, copy its secret once, send a test event and manage it", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_ADMIN, "Needs a tenant administrator in the disposable stack.");
  test.setTimeout(90000);
  await page.goto("/");
  await page.getByLabel("Tenant ID").fill(process.env.AGENTOS_TEST_TENANT!);
  await page.getByLabel("Access token").fill(process.env.AGENTOS_TEST_ADMIN!);
  await page.getByRole("button", { name: "Connect workspace" }).click();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("link", { name: "Webhooks" }).click();
  await expect(page.getByRole("heading", { name: "Webhooks", level: 1 })).toBeVisible();

  // The API checks left their fixture receiver with delivered events.
  const fixture = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Fixture receiver" }) });
  await expect(fixture).toContainText("Active");
  await expect(fixture).toContainText("Includes output");
  await expect(fixture).toContainText("hooks.fixture.internal");

  await page.getByRole("button", { name: "Add webhook" }).click();
  const form = page.getByRole("form", { name: "Add a webhook" });
  await form.getByLabel("Endpoint URL").fill("http://hooks.fixture.internal:9100/ok");
  await form.getByLabel("Description").fill("Browser receiver");
  await form.getByLabel("Run failed").uncheck();
  await form.getByLabel("Run cancelled").check();
  await form.getByRole("button", { name: "Add webhook" }).click();

  // The secret is shown once, then only its effects remain.
  const reveal = page.getByRole("region", { name: "New signing secret" });
  await expect(reveal.getByLabel("Signing secret")).toHaveText(/^whsec_[A-Za-z0-9+/]{43}=$/);
  await reveal.getByRole("button", { name: "Done" }).click();
  await expect(reveal).toHaveCount(0);

  const card = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Browser receiver" }) });
  await expect(card).toContainText("Run succeeded");
  await expect(card).toContainText("Run cancelled");
  await expect(card).not.toContainText("Run failed");
  await card.getByRole("button", { name: "Send test event" }).click();
  const log = card.getByRole("region", { name: "Deliveries to hooks.fixture.internal:9100" });
  const row = log.getByRole("row").filter({ hasText: "Test event" });
  await expect(row).toContainText("Delivered", { timeout: 20000 });
  await expect(row).toContainText("HTTP 204");
  await row.getByRole("button", { name: "Body" }).click();
  await expect(log.locator("pre.json")).toContainText('"type": "webhook.test"');

  await card.getByRole("button", { name: "Pause" }).click();
  await expect(card.locator(".tool-card-head")).toContainText("Paused");
  await card.getByRole("button", { name: "Resume" }).click();
  await expect(card.locator(".tool-card-head")).toContainText("Active");

  await card.getByRole("button", { name: "Rotate secret" }).click();
  await card.getByRole("group", { name: "Rotate the secret of Browser receiver" }).getByRole("button", {
    name: "Rotate secret",
  }).click();
  await expect(page.getByRole("region", { name: "New signing secret" }).getByLabel("Signing secret")).toHaveText(/^whsec_/);
  await expect(card).toContainText("Previous secret valid until");
  await page.getByRole("button", { name: "Done" }).click();

  await card.getByRole("button", { name: "Delete Browser receiver" }).click();
  await card.getByRole("group", { name: "Delete Browser receiver" }).getByRole("button", { name: "Delete" }).click();
  await expect(page.getByRole("heading", { name: "Browser receiver" })).toHaveCount(0);
  await page.getByRole("button", { name: "Disconnect" }).click();
});
