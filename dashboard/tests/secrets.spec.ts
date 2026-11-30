import { expect, test } from "@playwright/test";

test.use({
  baseURL: process.env.AGENTOS_TEST_URL ?? "http://127.0.0.1:8080",
  channel: process.env.AGENTOS_BROWSER_CHANNEL,
});

test("store a secret, use it in an HTTP tool and delete it without ever showing the value", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_ADMIN, "Needs a tenant administrator in the disposable stack.");
  const value = "browser-secret-value-" + Date.now();
  await page.goto("/");
  await page.getByLabel("Tenant ID").fill(process.env.AGENTOS_TEST_TENANT!);
  await page.getByLabel("Access token").fill(process.env.AGENTOS_TEST_ADMIN!);
  await page.getByRole("button", { name: "Connect workspace" }).click();
  const nav = page.getByRole("navigation", { name: "Workspace" });
  await nav.getByRole("link", { name: "Tools", exact: true }).click();
  const panel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Workspace secrets" }) });
  await expect(panel.getByRole("row").filter({ hasText: "other_token" })).toContainText("Not used");

  await panel.getByRole("button", { name: "Add secret" }).click();
  const add = page.getByRole("form", { name: "Add a secret" });
  await add.getByLabel("Secret name").fill("browser_token");
  await add.getByLabel("Value").fill(value);
  await expect(add.getByLabel("Value")).toHaveAttribute("type", "password");
  await add.getByRole("button", { name: "Save secret" }).click();
  const row = panel.getByRole("row").filter({ hasText: "browser_token" });
  await expect(row).toContainText("v1");
  await row.getByRole("button", { name: "Replace" }).click();
  await page.getByRole("form", { name: "Replace browser_token" }).getByLabel("New value for browser_token").fill(value + "-2");
  await page.getByRole("button", { name: "Replace value" }).click();
  await expect(row).toContainText("v2");

  const tools = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Workspace HTTP tools" }) });
  await tools.getByRole("button", { name: "Define HTTP tool" }).click();
  const form = page.getByRole("form", { name: "HTTP tool definition" });
  await form.getByLabel("Name", { exact: true }).fill("fixture_keyed");
  await form.getByLabel("Description").fill("Read an item with a key.");
  await form.getByLabel("URL").fill("https://api.fixture.test/v1/keyed/{item}");
  await form.getByLabel("Input name").fill("item");
  await form.getByLabel("Send a secret").selectOption("header");
  await form.getByRole("combobox", { name: "Secret", exact: true }).selectOption("browser_token");
  await form.getByLabel("Header name").fill("X-Fixture-Key");
  await form.getByRole("button", { name: "Save tool version" }).click();
  const card = tools.getByRole("article").filter({ has: page.getByRole("heading", { name: "fixture_keyed" }) });
  await expect(card).toContainText("X-Fixture-Key header from browser_token");
  await expect(row).toContainText("fixture_keyed");

  await row.getByRole("button", { name: "Delete browser_token" }).click();
  const confirm = panel.getByRole("group", { name: "Delete browser_token" });
  await expect(confirm).toContainText("fixture_keyed will fail until you add it again.");
  await confirm.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(panel.getByRole("row").filter({ hasText: "browser_token" })).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText(value);
  await page.getByRole("button", { name: "Disconnect" }).click();
});
