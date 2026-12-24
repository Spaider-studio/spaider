import { expect, test, type Page } from "@playwright/test";
import { api, login, loginWithKey, rig, watch } from "./rig";

/** A knowledge base of its own for each test, with one fact in it. */
async function kb(name: string, ...facts: string[]): Promise<string> {
  const { agent } = await api<{ agent: { id: string } }>("POST", "/agents", rig().keys.owner, {
    name: `${name} ${Date.now()}`,
    description: "made by a browser test",
  });
  for (const text of facts) await api("POST", "/ingest/sync", rig().keys.owner, { agent_id: agent.id, text });
  return agent.id;
}

const choose = async (page: Page, id: string) => {
  await page.getByLabel("Knowledge base", { exact: true }).selectOption(id);
};

test("knowledge is proposed from another knowledge base, approved, and answers a question there", async ({ page }) => {
  const source = await kb("From", "We deploy the shop with Fly.io.");
  const target = await kb("Into");
  const seen = watch(page);
  await login(page, "owner");
  await page.goto("/sharing");
  await choose(page, target);

  await page.getByText("Propose knowledge from another knowledge base").click();
  await page.getByLabel("Copy from").selectOption(source);
  await page.getByLabel("What about?").fill("deploy the shop");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByLabel("We deploy the shop with Fly.io.").check();
  await page.getByLabel("Title of the proposal").fill("How we deploy");
  await page.getByRole("button", { name: /^Propose 1 for/ }).click();

  const entry = page.getByRole("listitem").filter({ hasText: "How we deploy" });
  await entry.getByRole("button", { name: "How we deploy" }).click();
  await expect(page.getByText("New: We deploy the shop with Fly.io.")).toBeVisible();
  await entry.getByRole("button", { name: "Approve" }).click();
  await expect(entry.getByRole("button", { name: "Revert" })).toBeVisible();
  const found = await api<{ results: { text: string }[] }>("POST", "/recall", rig().keys.owner, { agent_id: target, query: "deploy the shop" });
  expect(found.results.map((hit) => hit.text)).toEqual(["We deploy the shop with Fly.io."]);
  expect(seen.consoleErrors).toEqual([]);
});

test("a grant is asked for with an end, and says when that is", async ({ page }) => {
  const source = await kb("Read");
  const target = await kb("Reader");
  await login(page, "owner");
  await page.goto("/sharing");
  await choose(page, target);
  await page.getByLabel(/^Let .* read from/).selectOption(source);
  await page.getByLabel("Ends").selectOption("7");
  await page.getByRole("button", { name: "Request access" }).click();
  const grant = page.getByRole("listitem").filter({ hasText: "→" });
  await grant.getByRole("button", { name: "Approve" }).click();
  await expect(grant).toContainText(/active, up to clearance 1, until /);
});

test("a disabled account is told so, and works again with a new key", async ({ page, browser }) => {
  const name = `Ana ${Date.now()}`;
  const ana = await api<{ id: string; api_key: string }>("POST", "/users", rig().keys.owner, { name });
  await api("PUT", `/agents/${Object.values(rig().kbs)[0]}/members/${ana.id}`, rig().keys.owner, { role: "reader" });
  await login(page, "owner");
  await page.goto("/members");
  const account = page.getByRole("listitem").filter({ has: page.getByLabel(`Clearance for ${name}`) });
  await page.getByLabel(`Clearance for ${name}`).selectOption("2");
  await account.getByRole("button", { name: "Disable" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Disable" }).click();
  await expect(account.getByText("disabled")).toBeVisible();

  const other = await (await browser.newContext()).newPage();
  await other.goto("/login");
  await other.getByLabel("API key").fill(ana.api_key);
  await other.getByRole("button", { name: "Sign in" }).click();
  await expect(other.getByRole("alert").filter({ hasText: "This account is disabled" })).toBeVisible();

  await account.getByRole("button", { name: "Enable" }).click();
  await expect(page.getByText(`New key for ${name}`)).toBeVisible();
  const key = (await page.locator("code, input").filter({ hasText: /^sk-/ }).first().textContent()) ?? "";
  await loginWithKey(other, key.trim());
  await other.context().close();
});

test("replacing one's own key signs in again with the new one", async ({ page }) => {
  const mia = await api<{ id: string; api_key: string }>("POST", "/users", rig().keys.owner, { name: `Mia ${Date.now()}` });
  await api("PUT", `/agents/${Object.values(rig().kbs)[0]}/members/${mia.id}`, rig().keys.owner, { role: "reader" });
  await loginWithKey(page, mia.api_key);
  await page.goto("/settings");
  await page.getByRole("button", { name: "Replace my key" }).click();
  const signedIn = page.waitForResponse((r) => r.url().endsWith("/auth/session") && r.request().method() === "POST");
  await page.getByRole("dialog").getByRole("button", { name: "Replace" }).click();
  await expect(page.getByText("Your new key")).toBeVisible();
  expect((await signedIn).ok()).toBe(true);
  await page.goto("/reviews");
  await expect(page.getByRole("heading", { name: "Reviews" })).toBeVisible();
  await expect(api("GET", "/auth/whoami", mia.api_key)).rejects.toThrow("401");
});

test("a new key stays on the page even if signing in with it fails", async ({ page }) => {
  const mia = await api<{ id: string; api_key: string }>("POST", "/users", rig().keys.owner, { name: `Mia ${Date.now()}` });
  await api("PUT", `/agents/${Object.values(rig().kbs)[0]}/members/${mia.id}`, rig().keys.owner, { role: "reader" });
  await loginWithKey(page, mia.api_key);
  await page.goto("/settings");
  await page.route("**/auth/session", (route) => route.abort());
  await page.getByRole("button", { name: "Replace my key" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Replace" }).click();
  await expect(page.getByText("Your new key")).toBeVisible();
  await expect(page.getByText("The server cannot be reached.")).toBeVisible();

  // Back from the password manager, the menu asks for the number of reviews with the session that has ended.
  const comeBack = () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  const refused = page.waitForResponse((r) => r.status() === 401);
  await comeBack();
  await refused;
  await expect(page.getByText("Your new key")).toBeVisible();
  await page.getByRole("button", { name: "Done" }).click();
  await comeBack();
  await expect(page).toHaveURL(/\/login/);
});

test("the usage page counts what was written and asked", async ({ page }) => {
  const id = await kb("Used", "The canteen closes at 2 pm.");
  await api("POST", "/query", rig().keys.owner, { agent_id: id, question: "When does the canteen close?" });
  await login(page, "owner");
  await page.goto("/usage");
  await choose(page, id);
  await expect(page.getByRole("img", { name: /^Written: 1 in 30 days/ })).toBeVisible();
  await expect(page.getByRole("img", { name: /^Asked: 1 in 30 days/ })).toBeVisible();
  await expect(page.getByRole("cell", { name: "rig-owner" })).toBeVisible();
});

test("a knowledge base can stop asking what is still true", async ({ page }) => {
  const id = await kb("Old", "The canteen is on the second floor.");
  await login(page, "owner");
  await page.goto("/reviews");
  await choose(page, id);
  await page.getByRole("button", { name: "Still true?" }).click();
  await expect(page.getByText("Everything here was written, confirmed or used since.")).toBeVisible();
  await page.getByLabel("Ask after").selectOption("0");
  await expect(page.getByText("This knowledge base does not ask.")).toBeVisible();
});
