import { expect, test, type Page } from "@playwright/test";

test.use({
  baseURL: process.env.AGENTOS_TEST_URL ?? "http://127.0.0.1:8080",
  channel: process.env.AGENTOS_BROWSER_CHANNEL,
});

const tenant = process.env.AGENTOS_TEST_TENANT!;

async function connect(page: Page, token: string) {
  await page.goto("/");
  await page.getByLabel("Tenant ID").fill(tenant);
  await page.getByLabel("Access token").fill(token);
  await page.getByRole("button", { name: "Connect workspace" }).click();
}

// The fixture model chooses the agent a request names, and answers every routed run with "ok".
test("ask in plain language, follow the chosen agent's run and change an agent's routing", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_DEVELOPER, "Needs the disposable stack's developer.");
  test.setTimeout(90000);
  await connect(page, process.env.AGENTOS_TEST_DEVELOPER!);
  const nav = page.getByRole("navigation", { name: "Workspace" });
  await nav.getByRole("link", { name: "Ask" }).click();
  await expect(page.getByRole("heading", { name: "Ask", level: 1 })).toBeVisible();

  // The router's choices are listed, and the agents it cannot choose say why.
  const agents = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Agents the router can choose" }) });
  await expect(agents.getByRole("link", { name: "Routing echo" })).toBeVisible();
  await agents.getByText(/Not available to the router/).click();
  await expect(agents).toContainText("Routing mock: Its newest published version uses the mock or built-in provider");
  await expect(agents).toContainText("Routing hidden: Routing is turned off for this agent.");

  const prompt = "Routing echo: please say hello back from the browser";
  await page.getByLabel("Request", { exact: true }).fill(prompt);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const request = page.getByRole("region", { name: "Request and answer" });
  await expect(request).toContainText(prompt);
  await expect(request).toContainText("Routed to Routing echo", { timeout: 30000 });
  await expect(request).toContainText("Chosen by fixture-model");
  await expect(request).toContainText("The request names it.");
  await expect(request.getByLabel("Run outcome")).toContainText("ok", { timeout: 30000 });
  await expect(page.getByLabel("Request", { exact: true })).toHaveValue("");
  await expect(page.getByRole("table")).toContainText(prompt);

  // The run names the request it answers, and leads back to it.
  await request.getByRole("link", { name: "Open the run timeline" }).click();
  await expect(page.getByRole("heading", { name: "Run details" })).toBeVisible();
  await expect(page.getByText(prompt)).toBeVisible();
  await expect(page.getByText("The model fixture-model: The request names it.")).toBeVisible();
  await page.getByRole("link", { name: "View the request" }).click();
  await expect(page.getByRole("region", { name: "Request and answer" })).toContainText("Routed to Routing echo");

  // Ctrl+Enter sends. A request no agent fits starts no run.
  await page.getByLabel("Request", { exact: true }).fill("Plan a holiday for me, nothing fits");
  await page.getByLabel("Request", { exact: true }).press("Control+Enter");
  await expect(page.getByRole("region", { name: "Request and answer" })).toContainText("No agent fits this request", {
    timeout: 30000,
  });
  await expect(page.getByRole("region", { name: "Request and answer" })).toContainText("Nothing fits.");
  await expect(page.getByRole("region", { name: "Request and answer" }).getByLabel("Run outcome")).toHaveCount(0);

  // Turning routing off for an agent takes it out of the router's choices.
  await agents.getByRole("link", { name: "Routing echo" }).click();
  const routing = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Routing" }) });
  await expect(routing).toContainText("The router can choose this agent");
  await routing.getByLabel("Description for the router").fill("Repeats a parrot phrase back, politely.");
  await routing.getByLabel("Let the router choose this agent").uncheck();
  await routing.getByRole("button", { name: "Save routing" }).click();
  await expect(routing.getByRole("status")).toHaveText("Saved.");
  await expect(routing).toContainText("Routing is turned off for this agent.");
  await routing.getByLabel("Let the router choose this agent").check();
  await routing.getByRole("button", { name: "Save routing" }).click();
  await expect(routing).toContainText("The router can choose this agent");
  await page.getByRole("link", { name: "Agent registry" }).click();
  await expect(page.getByRole("row", { name: /Routing echo/ })).toContainText("Repeats a parrot phrase back, politely.");
});

test("viewers read requests and answers but cannot ask", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_VIEWER, "Needs the disposable stack's viewer.");
  await connect(page, process.env.AGENTOS_TEST_VIEWER!);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("link", { name: "Ask" }).click();
  await expect(page.getByText("Your role can read requests and answers.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Ask", exact: true })).toHaveCount(0);
  await expect(page.getByRole("table")).toContainText("Routing echo: please say hello back from the browser");
  await page.getByRole("link", { name: "Routing echo" }).first().click();
  const routing = page.locator(".panel").filter({ has: page.getByRole("heading", { name: "Routing" }) });
  await expect(routing).toContainText("Routing is on for this agent.");
  await expect(routing.getByRole("button", { name: "Save routing" })).toHaveCount(0);
});
