import { expect, test, type Page } from "@playwright/test";

test.use({
  baseURL: process.env.AGENTOS_TEST_URL ?? "http://127.0.0.1:8080",
  channel: process.env.AGENTOS_BROWSER_CHANNEL,
});

const tenant = process.env.AGENTOS_TEST_TENANT!;

/** Open a page inside the app, keeping the session that lives only in this tab's memory. */
async function open(page: Page, path: string) {
  await page.evaluate((to) => {
    history.pushState(null, "", to);
    dispatchEvent(new PopStateEvent("popstate"));
  }, path);
}

async function connect(page: Page, token: string) {
  await page.goto("/");
  await page.getByLabel("Tenant ID").fill(tenant);
  await page.getByLabel("Access token").fill(token);
  await page.getByRole("button", { name: "Connect workspace" }).click();
}

test("create a schedule, run it now, pause, edit and delete it", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_DEVELOPER, "Needs the disposable stack's developer.");
  test.setTimeout(90000);
  await connect(page, process.env.AGENTOS_TEST_DEVELOPER!);
  const nav = page.getByRole("navigation", { name: "Workspace" });
  await nav.getByRole("link", { name: "Schedules" }).click();
  await expect(page.getByRole("heading", { name: "Schedules", level: 1 })).toBeVisible();

  await page.getByRole("button", { name: "New schedule" }).click();
  const form = page.getByRole("form", { name: "New schedule" });
  await form.getByLabel("Name", { exact: true }).fill("Browser digest");
  await form.getByLabel("Agent", { exact: true }).selectOption({ label: "Scheduled digest" });
  await expect(form.getByLabel("Version", { exact: true })).toHaveValue("");
  await form.getByLabel("Repeat", { exact: true }).selectOption("weekdays");
  await form.getByLabel("Time", { exact: true }).fill("07:45");
  await form.getByLabel("Time zone", { exact: true }).selectOption("Asia/Kolkata");
  await expect(form.getByLabel("Schedule preview")).toContainText("Weekdays at 07:45");
  await expect(form.getByLabel("Schedule preview")).toContainText("Next:");
  await form.getByLabel("Run input (JSON)").fill('{"text": "from the browser"}');
  await form.getByRole("button", { name: "Create schedule" }).click();
  await expect(form).toHaveCount(0);

  const card = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Browser digest" }) });
  await expect(card).toContainText("Weekdays at 07:45");
  await expect(card).toContainText("Asia/Kolkata");
  await expect(card).toContainText("its newest published version, one run at a time");
  await expect(card).toContainText("Not run yet");

  // Run now opens the new run, which names its schedule.
  await card.getByRole("button", { name: "Run now" }).click();
  await expect(page.getByRole("heading", { name: "Run details" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Browser digest" })).toBeVisible();
  await expect(page.getByLabel("Run outcome")).toContainText("from the browser", { timeout: 30000 });

  await nav.getByRole("link", { name: "Schedules" }).click();
  await card.getByRole("button", { name: "History" }).click();
  await expect(card.getByRole("region", { name: "History of Browser digest" })).toContainText("Run now started");

  await card.getByRole("button", { name: "Pause" }).click();
  await expect(card.locator(".tool-card-head")).toContainText("Paused");
  await expect(card).toContainText("Next run");
  await card.getByRole("button", { name: "Resume" }).click();
  await expect(card.locator(".tool-card-head")).toContainText("Active");

  // A custom expression opens again as custom, and the preview explains it.
  await card.getByRole("button", { name: "Edit" }).click();
  const edit = card.getByRole("form", { name: "Edit schedule" });
  await expect(edit.getByLabel("Repeat", { exact: true })).toHaveValue("weekdays");
  await edit.getByLabel("Repeat", { exact: true }).selectOption("custom");
  await edit.getByLabel("Cron expression", { exact: true }).fill("*/30 8-18 * * 1-5");
  await expect(edit.getByLabel("Schedule preview")).toContainText("*/30 8-18 * * 1-5");
  await edit.getByLabel("Cron expression", { exact: true }).fill("0 25 * * *");
  await expect(edit.getByLabel("Schedule preview")).toContainText("hour must be from 0 to 23");
  await expect(edit.getByRole("button", { name: "Save changes" })).toBeDisabled();
  await edit.getByLabel("Cron expression", { exact: true }).fill("*/30 8-18 * * 1-5");
  await edit.getByRole("button", { name: "Save changes" }).click();
  await expect(card).toContainText("Cron */30 8-18 * * 1-5");

  await card.getByRole("button", { name: "Delete Browser digest" }).click();
  await card.getByRole("group", { name: "Delete Browser digest" }).getByRole("button", { name: "Delete" }).click();
  await expect(page.getByRole("heading", { name: "Browser digest" })).toHaveCount(0);
});

test("pause a running run between steps and resume it", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_DEVELOPER, "Needs the disposable stack's developer.");
  test.setTimeout(120000);
  const token = process.env.AGENTOS_TEST_DEVELOPER!;
  const api = `/v1/tenants/${tenant}`;
  const headers = { Authorization: "Bearer " + token };
  // The fixture model's long mode makes 25 slow calls, which leaves time to pause between them.
  const agents = await (await page.request.get(api + "/agents?limit=100", { headers })).json();
  const agent = agents.items.find((a: { name: string }) => a.name === "Scheduled report");
  const versions = await (await page.request.get(`${api}/agents/${agent.id}/versions`, { headers })).json();
  const remote = versions.items.find((v: { provider: string; state: string }) =>
    v.provider === "openai-compatible" && v.state === "PUBLISHED");
  const submitted = await page.request.post(api + "/runs", {
    headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
    data: { agent_version_id: remote.id, input: { mode: "long" } },
  });
  const run = await submitted.json();

  await connect(page, token);
  await open(page, "/runs/" + run.id);
  await expect(page.locator(".heading .state")).toHaveText("running", { timeout: 20000 });
  await page.getByRole("button", { name: "Pause" }).click();
  await expect(page.getByLabel("Run outcome")).toContainText("Paused", { timeout: 20000 });
  await expect(page.getByLabel("Run outcome")).toContainText("continues from its last checkpoint");
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.getByLabel("Run outcome")).toContainText("Answer", { timeout: 60000 });
  await page.getByRole("button", { name: "Calls & attempts" }).click();
  await expect(page.getByRole("cell", { name: "PAUSED", exact: true })).toBeVisible();
});

test("a viewer sees schedules without changing them", async ({ page }) => {
  test.skip(!process.env.AGENTOS_TEST_VIEWER, "Needs the disposable stack's viewer.");
  await connect(page, process.env.AGENTOS_TEST_VIEWER!);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("link", { name: "Schedules" }).click();
  await expect(page.getByRole("heading", { name: "Leap day digest" })).toBeVisible();
  await expect(page.getByRole("button", { name: "New schedule" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Run now" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^History/ }).first()).toBeVisible();
});
