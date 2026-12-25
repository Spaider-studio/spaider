/**
 * Reviews, from an agent's proposal to what the memory says afterwards.
 *
 * Every test has a knowledge base and people of its own, so they do not disturb
 * each other. The language model is the rig's stub: it calls every candidate
 * outdated, so whatever is replaced without asking was decided by the wording.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Browser, type Page } from "@playwright/test";
import { api, loginWithKey, rig, watch } from "./rig";

type World = {
  kb: string;
  name: string;
  keys: Record<"editor" | "steward" | "writer" | "agent", string>;
  say: (who: keyof World["keys"], text: string, source?: string) => Promise<{ proposal_id?: string }>;
  memorySays: (query: string) => Promise<string>;
};

async function world(mode: "off" | "contributors", supersede = false, agentName = "coding agent"): Promise<World> {
  const owner = rig().keys.owner;
  const name = `reviews ${Date.now()}-${Math.floor(Math.random() * 1000)}`;
  const { agent } = await api<{ agent: { id: string } }>("POST", "/agents", owner, { name, clearance_level: 5 });
  const keys = {} as World["keys"];
  for (const [who, role] of [["editor", "editor"], ["steward", "steward"], ["writer", "contributor"]] as const) {
    const person = await api<{ id: string; api_key: string }>("POST", "/users", owner, { name: `${who} of ${name}`, clearance_level: 3 });
    await api("PUT", `/agents/${agent.id}/members/${person.id}`, owner, { role });
    keys[who] = person.api_key;
  }
  const account = await api<{ api_key: string }>("POST", `/agents/${agent.id}/service-accounts`, owner, {
    name: agentName,
    role: "contributor",
  });
  keys.agent = account.api_key;
  await api("POST", `/agents/${agent.id}/supersession`, owner, { supersede });
  await api("PUT", `/reviews/mode?agent_id=${agent.id}`, keys.steward, { mode });
  return {
    kb: agent.id,
    name,
    keys,
    say: (who, text, source) => api("POST", "/ingest/sync", keys[who], { text, agent_id: agent.id, source }),
    memorySays: async (query) => JSON.stringify(await api("POST", "/recall", keys.editor, { agent_id: agent.id, query })),
  };
}

/** Everyone here sees one knowledge base, so it is the one that opens. */
async function reviewsFor(page: Page, key: string) {
  await loginWithKey(page, key);
  await counter(page).click();
  await expect(page.getByRole("heading", { level: 1, name: /review/i })).toBeVisible();
}

async function second(browser: Browser): Promise<Page> {
  return (await browser.newContext()).newPage();
}

/** Contradictions are looked for after the answer to a write, so a dispute appears a moment later. */
const waiting = (key: string, count: number) =>
  expect.poll(async () => (await api<{ waiting: number }>("GET", "/reviews/count", key)).waiting).toBe(count);

const entry = (page: Page, text: string) => page.getByRole("listitem").filter({ hasText: text });
const openEntry = (page: Page, text: string) => entry(page, text).getByRole("button", { name: text }).first().click();
// In the menu. The first steps link there as well.
const counter = (page: Page) => page.locator('nav a[href="/reviews"]');

test("an agent proposes, a person accepts and names what it replaces, and takes it back", async ({ page }) => {
  const { keys, say, memorySays } = await world("contributors");
  await say("editor", "We deploy with Heroku.", "wiki");
  await say("agent", "We deploy with Fly.io since the spring.", "coding-agent");
  expect(await memorySays("How do we deploy?")).not.toContain("Fly.io");

  await reviewsFor(page, keys.editor);
  const seen = watch(page);
  await expect(counter(page)).toContainText("1 waiting for you");
  const proposal = entry(page, "Fly.io");
  await expect(proposal.getByRole("button", { name: "Accept" })).toHaveCount(0);
  await openEntry(page, "We deploy with Fly.io since the spring.");
  await proposal.getByLabel("We deploy with Heroku.").check();
  await proposal.getByRole("button", { name: "Accept" }).click();

  await expect(proposal.getByRole("group", { name: "No longer current" })).toContainText("Heroku");
  await expect(counter(page)).not.toContainText("waiting for you");
  let memory = await memorySays("How do we deploy?");
  expect(memory).toContain("Fly.io");
  expect(memory).not.toContain("Heroku");

  await proposal.getByRole("button", { name: "Undo…" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Undo" }).click();
  await expect(proposal.getByRole("group", { name: "Current again" })).toContainText("Heroku");
  memory = await memorySays("How do we deploy?");
  expect(memory).toContain("Heroku");
  expect(memory).not.toContain("Fly.io");
  expect(seen.consoleErrors).toEqual([]);
  expect(seen.failedRequests).toEqual([]);
});

test("someone without edit rights is told that it waits, and later why it was rejected", async ({ page, browser }) => {
  const { keys } = await world("contributors");
  const text = "The demo runs on Tuesdays.";
  await reviewsFor(page, keys.writer);
  await page.locator('a[href="/studio"]').first().click();
  await page.getByPlaceholder("Paste text, articles, conversation logs…").fill(text);
  await page.getByRole("button", { name: "Add", exact: true }).first().click();
  await expect(page.getByText("Waiting for review.")).toBeVisible();
  await page.getByRole("link", { name: "Open reviews" }).click();

  await expect(page.getByText("What you proposed, and what became of it.")).toBeVisible();
  await openEntry(page, text);
  await expect(page.getByText("Someone else has to decide this.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Accept" })).toHaveCount(0);
  await expect(counter(page)).not.toContainText("waiting for you");

  const reviewer = await second(browser);
  await reviewsFor(reviewer, keys.editor);
  await openEntry(reviewer, text);
  await reviewer.getByRole("button", { name: "Reject…" }).click();
  await reviewer.getByLabel(/^Reason/).fill("It runs on Fridays.");
  await reviewer.getByRole("button", { name: "Reject", exact: true }).click();
  await expect(entry(reviewer, text)).toContainText("Reason: It runs on Fridays.");
  await reviewer.context().close();

  await page.getByRole("button", { name: "Decided" }).click();
  await openEntry(page, text);
  await expect(entry(page, text)).toContainText("Reason: It runs on Fridays.");
});

test("what was replaced without asking is listed, and undoing it opens a dispute", async ({ page }) => {
  const { keys, say, memorySays } = await world("off", true);
  await say("editor", "The CEO of Zephyr is Ana Roth.");
  await say("editor", "Tom Beck replaced Ana Roth as CEO of Zephyr.");
  await expect.poll(() => memorySays("CEO of Zephyr")).not.toContain("is Ana Roth");

  await reviewsFor(page, keys.editor);
  await expect(page.getByText("Reviews are off here")).toBeVisible();
  await page.getByRole("button", { name: "Replaced without asking" }).click();
  await expect(page.getByRole("listitem")).toHaveCount(1);
  await openEntry(page, "Tom Beck replaced Ana Roth as CEO of Zephyr.");
  await expect(page.getByRole("group", { name: "Older statement" })).toHaveText("The CEO of Zephyr is Ana Roth.");
  await expect(page.getByText(/written by editor of/)).toHaveCount(2);

  await page.getByRole("button", { name: "Undo…" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Undo" }).click();
  await expect(page.getByRole("button", { name: "Both are true" })).toBeVisible();
  await expect(counter(page)).toContainText("1 waiting for you");
  expect(await memorySays("CEO of Zephyr")).toContain("is Ana Roth");
});

test("a dispute can be settled with the keyboard alone", async ({ page, browserName }) => {
  const { keys, say, memorySays } = await world("off", true);
  await say("editor", "The owner of the billing service is Team Falcon.");
  await say("writer", "The owner of the billing service is Team Heron.");
  await waiting(keys.editor, 1);
  await reviewsFor(page, keys.editor);
  const head = page.getByRole("listitem").getByRole("button").first();
  await expect(head).toContainText("Contradicts an older statement");

  await head.focus();
  await page.keyboard.press("Enter");
  const use = page.getByRole("button", { name: "Use the new one" });
  await expect(use).toBeVisible();
  // On a Mac, Tab in Safari only goes to text fields, unless a setting says otherwise. With Alt it goes to buttons too.
  const next = browserName === "webkit" && process.platform === "darwin" ? "Alt+Tab" : "Tab";
  for (let i = 0; i < 10 && !(await use.evaluate((node) => node === document.activeElement)); i++) {
    await page.keyboard.press(next);
  }
  await page.keyboard.press("Enter");

  await expect(page.getByRole("button", { name: "Undo…" })).toBeVisible();
  await expect(head).toBeFocused();
  const memory = await memorySays("owner of the billing service");
  expect(memory).toContain("Team Heron");
  expect(memory).not.toContain("Team Falcon");
});

test("two people deciding at once: the second one sees what the first one did", async ({ page, browser }) => {
  const { keys, say } = await world("contributors");
  const text = "The staging server runs in Frankfurt.";
  await say("agent", text);
  const other = await second(browser);
  await reviewsFor(page, keys.editor);
  await reviewsFor(other, keys.steward);
  for (const one of [page, other]) {
    await openEntry(one, text);
    await expect(one.getByRole("button", { name: "Accept" })).toBeVisible();
  }

  await page.getByRole("button", { name: "Reject…" }).click();
  await page.getByRole("button", { name: "Reject", exact: true }).click();
  await expect(entry(page, text)).toContainText("Rejected by editor of");
  await other.getByRole("button", { name: "Accept" }).click();

  await expect(entry(other, text)).toContainText("already rejected");
  await expect(entry(other, text)).toContainText("Rejected by editor of");
  await expect(other.getByRole("button", { name: "Accept" })).toHaveCount(0);
  await other.context().close();
});

test("a steward decides who has to wait, an editor only reads it", async ({ page, browser }) => {
  const { keys, say, memorySays } = await world("off");
  await reviewsFor(page, keys.steward);
  await page.getByText("Who has to wait: Off").click();
  await page.getByLabel(/^Contributors/).click();
  await expect(page.getByText("Who has to wait: Contributors")).toBeVisible();
  await say("agent", "The backup runs at noon.");
  expect(await memorySays("backup")).not.toContain("at noon");

  const editor = await second(browser);
  await reviewsFor(editor, keys.editor);
  await editor.getByText("Who has to wait: Contributors").click();
  await expect(editor.getByText("Only stewards can change this.")).toBeVisible();
  await expect(editor.getByRole("radio")).toHaveCount(0);
  await editor.context().close();
});

test("older entries can be reached, and each appears once", async ({ page }) => {
  test.setTimeout(120_000);
  const { keys, say } = await world("contributors");
  for (let i = 1; i <= 30; i++) await say("agent", `Server number ${i} runs in Frankfurt.`);
  await reviewsFor(page, keys.editor);
  await expect(page.getByRole("listitem")).toHaveCount(25);
  await expect(counter(page)).toContainText("30 waiting for you");

  await page.getByRole("button", { name: "Show older ones" }).click();

  await expect(page.getByRole("listitem")).toHaveCount(30);
  const titles = await page.getByRole("listitem").locator("button > span:first-child").allInnerTexts();
  expect(new Set(titles).size).toBe(30);
  await expect(page.getByRole("button", { name: "Show older ones" })).toHaveCount(0);
});

for (const width of [1280, 375]) {
  test(`opened entries are accessible and fit at ${width}px, whatever the text is`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const { kb, keys, say } = await world("contributors", true, "a-coding-agent-with-a-name-without-any-break-in-it");
    await say("editor", "The owner of the billing service is Team Falcon.");
    await say("editor", "We deploy with Heroku.");
    await say("agent", `We deploy with <img src=x onerror="document.title='hacked'"> ${"Averylongword".repeat(30)}`, "x".repeat(150));
    await say("agent", Array.from({ length: 60 }, (_, i) => `Step ${i + 1}: check service ${i + 1}.`).join("\n"));
    await api("PUT", `/reviews/mode?agent_id=${kb}`, keys.steward, { mode: "off" });
    await say("writer", "The owner of the billing service is Team Heron.");
    await waiting(keys.editor, 3);
    await reviewsFor(page, keys.editor);
    const heads = page.locator("li > button[aria-expanded]");
    await expect(heads).toHaveCount(3);
    for (const head of await heads.all()) await head.click();
    await expect(page.getByText("Loading…")).toHaveCount(0);
    await page.getByText(/^Who has to wait/).click();
    await page.getByRole("button", { name: "Reject…" }).first().click();

    const check = async (what: string) => {
      const found = (await new AxeBuilder({ page } as never).analyze()).violations;
      const serious = found.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(serious.map((v) => `${v.id}: ${v.nodes[0].target}`), what).toEqual([]);
    };
    await check("opened entries");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1);
    // Nothing may be cut off at the edge of a card either.
    const cut = await page.locator("li *").evaluateAll((nodes) => {
      const card = (node: Element) => node.closest("li.rounded-lg")!.getBoundingClientRect().right;
      return nodes.filter((node) => node.getBoundingClientRect().right > card(node) + 1).map((node) => node.outerHTML.slice(0, 80));
    });
    expect(cut, "cut off").toEqual([]);
    const main = page.locator("main .overflow-y-auto").first();
    expect(await main.evaluate((node) => node.scrollWidth - node.clientWidth), "the page scrolls sideways").toBeLessThanOrEqual(1);
    expect(await page.title()).not.toBe("hacked");

    await page.getByRole("button", { name: "Replaced without asking" }).click();
    await page.getByRole("button", { name: "Decided" }).click();
    await expect(page.getByText("Nothing was decided yet.")).toBeVisible();
    await check("an empty list");

    await page.getByRole("button", { name: "Waiting" }).click();
    await openEntry(page, "The owner of the billing service is Team Heron.");
    await page.getByRole("button", { name: "Use the new one" }).click();
    // Others are waiting, so it folds up and the next one opens.
    await expect(page.getByRole("button", { name: "Accept", exact: true })).toBeVisible();
    await openEntry(page, "The owner of the billing service is Team Heron.");
    await page.getByRole("button", { name: "Undo…" }).click();
    await expect(page.getByRole("dialog")).toHaveCSS("opacity", "1"); // it fades in
    await check("the question before undoing");
  });
}

test("with several waiting, the next one opens after each decision, and nothing is accepted unread", async ({ page }) => {
  const { kb, keys } = await world("off");
  const statements = ["The shop sells kites.", "The office is in Kiel.", "Tests run at night."].map((text) => ({ text, source: "CLAUDE.md (2026-01-02)" }));
  await api("POST", "/reviews", keys.writer, { agent_id: kb, statements });
  await reviewsFor(page, keys.steward);

  const cards = page.locator("main li");
  await expect(cards).toHaveCount(3);
  await expect(page.getByRole("button", { name: "Accept" })).toHaveCount(0);
  await cards.nth(0).getByRole("button").first().click();
  // Whoever clicks twice has decided one, not two.
  const accept = (await cards.nth(0).getByRole("button", { name: "Accept" }).boundingBox())!;
  for (const pause of [150, 150, 0]) {
    await page.mouse.click(accept.x + 10, accept.y + accept.height / 2);
    await page.waitForTimeout(pause);
  }
  await expect(page.getByRole("button", { name: /^(Accept|Being written)/ }).last()).toBeVisible();
  await waiting(keys.steward, 2);

  await expect(cards.nth(1).getByRole("button", { name: "Accept" })).toBeVisible();
  await cards.nth(1).getByRole("button", { name: "Reject…" }).click();
  await page.keyboard.press("Enter");

  // Whoever uses the keyboard goes on from there.
  await expect(cards.nth(2).getByRole("button").first()).toBeFocused();
  await cards.nth(2).getByRole("button", { name: "Accept" }).click();
  await waiting(keys.steward, 0);
  // After the last one, its outcome stays open.
  await expect(cards.nth(2).getByRole("button", { name: "Undo…" })).toBeVisible();
});
