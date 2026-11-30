import { expect, test } from "@playwright/test";

test.use({
  baseURL: process.env.AGENTOS_TEST_URL ?? "http://127.0.0.1:8080",
  channel: process.env.AGENTOS_BROWSER_CHANNEL,
});

test("connect an MCP server, see discovery fail safely and add a discovered tool", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_ADMIN, "Needs a tenant administrator in the disposable stack.");
  test.setTimeout(60000);
  await page.goto("/");
  await page.getByLabel("Tenant ID").fill(process.env.AGENTOS_TEST_TENANT!);
  await page.getByLabel("Access token").fill(process.env.AGENTOS_TEST_ADMIN!);
  await page.getByRole("button", { name: "Connect workspace" }).click();
  const nav = page.getByRole("navigation", { name: "Workspace" });
  await nav.getByRole("link", { name: "Tools", exact: true }).click();
  const panel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "MCP servers" }) });

  // The API checks left the mcpfixture server discovered, with two of its tools added.
  const fixture = panel.getByRole("article").filter({ has: page.getByRole("heading", { name: "mcpfixture" }) });
  await expect(fixture).toContainText("4 tools");
  await expect(fixture.getByRole("row").filter({ hasText: "lookup" })).toContainText("Added as mcpfixture_lookup v1");
  await expect(fixture.getByRole("row").filter({ hasText: "broken" })).toContainText("must describe a JSON object");
  await expect(fixture.getByLabel("Add broken")).toBeDisabled();
  await expect(fixture.getByLabel("search only reads")).toBeChecked();
  await expect(fixture.getByLabel("create-item needs approval")).toBeDisabled();
  await fixture.getByLabel("Add search").check();
  await fixture.getByRole("button", { name: "Add 1 tool" }).click();
  await expect(fixture.getByRole("row").filter({ hasText: "search" })).toContainText("Added as mcpfixture_search v1");

  // A new server is discovered by a worker; its private address is refused and explained.
  await panel.getByRole("button", { name: "Connect MCP server" }).click();
  const form = page.getByRole("form", { name: "Connect an MCP server" });
  await form.getByLabel("Server name").fill("browser");
  await form.getByLabel("MCP endpoint URL").fill("https://api.fixture.test/browser/mcp");
  await form.getByRole("button", { name: "Connect and discover" }).click();
  const added = panel.getByRole("article").filter({ has: page.getByRole("heading", { name: "browser" }) });
  await expect(added).toContainText("discovery failed", { timeout: 30000 });
  await expect(added.getByRole("alert")).toContainText("tool_destination_denied");

  await added.getByRole("button", { name: "Disconnect browser" }).click();
  await added.getByRole("group", { name: "Disconnect browser" }).getByRole("button", { name: "Disconnect" }).click();
  await expect(panel.getByRole("heading", { name: "browser" })).toHaveCount(0);

  await nav.getByRole("link", { name: "Agents", exact: true }).click();
  await page.getByRole("link", { name: "MCP tools" }).click();
  await page.getByRole("button", { name: "New version" }).click();
  const grants = page.getByRole("group", { name: "Tool permissions" });
  await expect(grants.locator("label").filter({ hasText: "mcpfixture_search" })).toContainText("MCP");
  await page.getByRole("button", { name: "Disconnect" }).click();
});
