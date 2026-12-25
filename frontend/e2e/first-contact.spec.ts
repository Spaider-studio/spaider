/** What someone meets first: signing in, being signed in everywhere, signing out, and an empty memory. */
import { expect, test } from "@playwright/test";
import { api, comeBack, login, openCounted, rig } from "./rig";

test("the address from `spaider studio` signs in once, for every tab, until someone signs out", async ({ page, context }) => {
  const { code } = await api<{ code: string }>("POST", "/auth/login-code", rig().keys.owner);
  await page.goto(`/login?next=/reviews#code=${code}`);
  await expect(page).toHaveURL(/\/reviews\/?$/);
  await expect(page.getByRole("heading", { level: 1, name: /review/i })).toBeVisible();

  // Nothing that opens the memory can be read by a script on the page.
  const readable = await page.evaluate(() => JSON.stringify([{ ...sessionStorage }, { ...localStorage }, document.cookie, location.href]));
  expect(readable).not.toContain(rig().keys.owner);
  expect(readable).not.toContain(code);
  expect((await context.cookies()).filter((one) => one.name === "spaider_session").map((one) => [one.httpOnly, one.sameSite])).toEqual([[true, "Strict"]]);

  const tab = await context.newPage();
  await tab.goto("/members");
  await expect(tab.getByRole("heading", { name: "Members", exact: true })).toBeVisible();

  await page.getByRole("button", { name: /^Sign out/ }).click();
  await expect(page).toHaveURL(/\/login\/?$/);
  // The open one follows, and does not lead whoever signs in next to the page that was open.
  await expect(tab.getByRole("button", { name: "Sign in" })).toBeVisible();
  await expect(tab).toHaveURL(/\/login\/?$/);
  const later = await context.newPage();
  await later.goto("/members");
  await expect(later).toHaveURL(/\/login\/?\?next=/);

  // The same address again opens nothing.
  await page.goto("/studio");
  await expect(page).toHaveURL(/\/login/);
  await page.goto(`/login#code=${code}`);
  await page.reload();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  await expect(page).toHaveURL(/\/login/);
});

test("signing out leads to the plain sign-in page, whatever the menu is told meanwhile", async ({ page }) => {
  await login(page, "reader");
  await openCounted(page, "/settings");
  // The session is over on the server, and the menu hears of it before the answer to signing out is here.
  await page.route("**/auth/session", async (route) => {
    const answer = await route.fetch();
    const refused = page.waitForResponse((response) => response.status() === 401);
    await comeBack(page);
    await (await refused).finished();
    await route.fulfill({ response: answer });
  });
  const visited = new Set<string>();
  page.on("framenavigated", (frame) => visited.add(new URL(frame.url()).pathname.replace(/\/$/, "") + new URL(frame.url()).search));

  await page.getByRole("button", { name: /^Sign out/ }).click();

  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  expect([...visited]).toEqual(["/login"]);
});

test("signing out says so if the server cannot be reached, and works once it can", async ({ page }) => {
  await login(page, "reader");
  await openCounted(page, "/settings");
  const signOut = page.getByRole("button", { name: /^Sign out/ });
  await page.route("**/auth/session", (route) => route.abort("connectionrefused"));

  await signOut.click();
  const failed = page.getByRole("dialog", { name: "Signing out did not work" });
  await expect(failed).toBeVisible();
  await expect(page).toHaveURL(/\/settings\/?$/);
  await failed.getByRole("button", { name: "Try again" }).click();
  await expect(failed.getByRole("button", { name: "Try again" })).toBeEnabled();

  await page.unroute("**/auth/session");
  await failed.getByRole("button", { name: "Try again" }).click();
  await expect(page).toHaveURL(/\/login\/?$/);
  // The session is really over.
  await page.goto("/settings");
  await expect(page).toHaveURL(/\/login/);
});

test("the sign-in page says why, and what to do", async ({ page }) => {
  const owner = rig().keys.owner;
  const person = await api<{ id: string; api_key: string }>("POST", "/users", owner, { name: `Gone ${Date.now()}`, clearance_level: 1 });
  await api("DELETE", `/principals/${person.id}`, owner).catch(() => undefined); // answers without a body
  await page.goto("/login");
  await expect(page.getByText("spaider studio")).toBeVisible();

  await page.getByLabel("API key").fill(person.api_key);
  await page.getByRole("button", { name: "Sign in" }).click();
  // Next.js keeps an empty alert of its own on every page.
  const alert = page.getByRole("alert").filter({ hasText: /\w/ });
  await expect(alert).toContainText("This account is disabled");

  await page.route(/\/auth\/session/, (route) => route.abort("connectionrefused"));
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(alert).toContainText("cannot be reached");
  await expect(alert).toContainText("spaider up");
});

test("an empty memory shows the first steps, and follows along to the first decision", async ({ page }) => {
  test.setTimeout(120_000);
  const owner = rig().keys.owner;
  const name = `First ${Date.now()}`;
  const { agent } = await api<{ agent: { id: string } }>("POST", "/agents", owner, { name });
  const client = await api<{ api_key: string }>("POST", `/agents/${agent.id}/service-accounts`, owner, { name: "mcp-cursor", role: "contributor" });
  await login(page, "owner");
  await page.goto("/start");
  await page.getByLabel("Knowledge base", { exact: true }).selectOption({ label: name });
  await expect(page.getByText("Has a key: Cursor.")).toBeVisible();
  await expect(page.getByLabel("Done")).toHaveCount(1);

  await page.getByRole("button", { name: "Let me approve it first" }).click();
  await expect(page.getByText(/What an agent writes waits for you/)).toBeVisible();
  await api("POST", "/ingest/sync", client.api_key, { agent_id: agent.id, text: "We deploy the shop with Fly.io.", source: "cursor" });

  await page.getByRole("link", { name: "One statement waits for you" }).click();
  const entry = page.getByRole("listitem").filter({ hasText: "We deploy the shop with Fly.io." });
  await entry.getByRole("button", { name: "We deploy the shop with Fly.io." }).first().click();
  await entry.getByRole("button", { name: "Accept" }).click();
  await expect(entry.getByRole("button", { name: "Undo…" })).toBeVisible({ timeout: 30_000 });
  await page.goto("/start");
  await page.getByLabel("Knowledge base", { exact: true }).selectOption({ label: name });
  await expect(page.getByLabel("Done")).toHaveCount(3, { timeout: 15_000 });
});

test("a key that is pasted before the page has loaded can be used", async ({ page }) => {
  // On a slow connection, the form is there long before the scripts that make it work.
  let load = () => {};
  const slow = new Promise<void>((resolve) => (load = resolve));
  await page.route("**/*.js*", async (route) => {
    await slow;
    await route.continue();
  });
  await page.goto("/login", { waitUntil: "commit" });
  await page.getByLabel("API key").fill(rig().keys.owner);
  await expect(page.getByRole("button", { name: "Sign in" })).toBeDisabled();

  load();

  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/(reviews|studio|start)\/?$/);
});
