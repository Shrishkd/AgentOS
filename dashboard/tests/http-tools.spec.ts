import { expect, test } from "@playwright/test";

test.use({
  baseURL: process.env.AGENTOS_TEST_URL ?? "http://127.0.0.1:8080",
  channel: process.env.AGENTOS_BROWSER_CHANNEL,
});

test("define an HTTP tool, save a new version and grant only the latest", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_ADMIN, "Needs a tenant administrator in the disposable stack.");
  await page.goto("/");
  await page.getByLabel("Tenant ID").fill(process.env.AGENTOS_TEST_TENANT!);
  await page.getByLabel("Access token").fill(process.env.AGENTOS_TEST_ADMIN!);
  await page.getByRole("button", { name: "Connect workspace" }).click();
  const nav = page.getByRole("navigation", { name: "Workspace" });
  await nav.getByRole("link", { name: "Tools", exact: true }).click();
  const panel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Workspace HTTP tools" }) });
  await expect(panel).toContainText("Allowed hosts: api.fixture.test");
  // The API checks made four versions of fixture_lookup; the card shows the newest.
  const lookup = panel.getByRole("article").filter({ has: page.getByRole("heading", { name: "fixture_lookup" }) });
  await expect(lookup).toContainText("v4 · 3 older");
  await expect(lookup).toContainText("https://api.fixture.test/v1/items/{item}?view=full");

  await panel.getByRole("button", { name: "Define HTTP tool" }).click();
  const form = page.getByRole("form", { name: "HTTP tool definition" });
  await form.getByLabel("Name", { exact: true }).fill("fixture_status");
  await form.getByLabel("Description").fill("Read the status of one fixture order.");
  await form.getByLabel("URL").fill("https://api.fixture.test/v1/orders/{order}/status");
  await expect(form).toContainText("Add an input named order for the URL path.");
  await form.getByLabel("Input name").fill("order");
  await expect(form).not.toContainText("Add an input named");
  await form.getByLabel("URL").fill("https://elsewhere.example.com/v1/orders/{order}");
  await expect(form).toContainText("elsewhere.example.com is not an allowed host.");
  await form.getByRole("button", { name: "Save tool version" }).click();
  await expect(form.getByRole("alert")).toContainText("is not an allowed tool host");
  await form.getByLabel("URL").fill("https://api.fixture.test/v1/orders/{order}/status");
  await form.getByRole("radio", { name: /POST/ }).check();
  await expect(form.getByLabel("Require approval for each call")).toBeChecked();
  await expect(form.getByLabel("Require approval for each call")).toBeDisabled();
  await form.getByRole("radio", { name: /GET/ }).check();
  await form.getByRole("button", { name: "Save tool version" }).click();
  const status = panel.getByRole("article").filter({ has: page.getByRole("heading", { name: "fixture_status" }) });
  await expect(status).toContainText("v1");
  await expect(status).toContainText("Runs automatically");
  await expect(status.getByRole("list", { name: "fixture_status inputs" })).toContainText("order");

  await status.getByRole("button", { name: "New version" }).click();
  await expect(form.getByRole("heading", { name: "New version of fixture_status" })).toBeVisible();
  await expect(form.getByLabel("Input name")).toHaveValue("order");
  await form.getByLabel("Description").fill("Read the delivery status of one fixture order.");
  await form.getByRole("button", { name: "Add input" }).click();
  await form.getByLabel("Input name").nth(1).fill("detail");
  await form.getByLabel("Type").nth(1).selectOption("boolean");
  await form.getByLabel("Required").nth(1).uncheck();
  await form.getByRole("button", { name: "Save tool version" }).click();
  await expect(status).toContainText("v2 · 1 older");
  await expect(status).toContainText("delivery status");

  await nav.getByRole("link", { name: "Agents", exact: true }).click();
  await page.getByRole("link", { name: "HTTP tools" }).click();
  await page.getByRole("button", { name: "New version" }).click();
  const grants = page.getByRole("group", { name: "Tool permissions" });
  await expect(grants.getByText("fixture_status")).toHaveCount(1);
  await expect(grants.locator("label").filter({ hasText: "fixture_status" })).toContainText("v2");
  await expect(grants.locator("label").filter({ hasText: "fixture_lookup" })).toContainText("v4");
  await expect(grants.locator("label").filter({ hasText: "fixture_order" })).toContainText("Needs approval");
  await page.getByRole("button", { name: "Disconnect" }).click();
});
