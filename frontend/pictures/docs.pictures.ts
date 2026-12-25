/** The pictures in docs/images, taken of an invented webshop. See playwright.config.ts beside this file. */
import { statSync, writeFileSync } from "node:fs";
import path from "node:path";
import { expect, test, type Browser, type Locator, type Page } from "@playwright/test";
import { api, loginWithKey, rig } from "../e2e/rig";

const IMAGES = path.resolve(__dirname, "../../docs/images");
const MOST_BYTES = 150_000;

const KNOWN = [
  "We deploy the shop with Heroku.",
  "Refunds are paid within 14 days.",
  "Lea Brandt owns the checkout.",
  "Search runs on Meilisearch.",
];

/** Mira decides in "webshop" and manages "work". Lea sees one knowledge base, whose graph is drawn. */
type World = { mira: string; lea: string };
let world: World;

/** Everything in here is invented. */
test.beforeAll(async () => {
  const owner = rig().keys.owner;
  const create = async (name: string) =>
    (await api<{ agent: { id: string } }>("POST", "/agents", owner, { name, clearance_level: 3 })).agent.id;
  const person = (name: string) => api<{ id: string; api_key: string }>("POST", "/users", owner, { name, clearance_level: 3 });
  const agent = (kb: string, name: string) =>
    api<{ api_key: string }>("POST", `/agents/${kb}/service-accounts`, owner, { name, role: "contributor" });
  const allow = (kb: string, id: string, role: string) => api("PUT", `/agents/${kb}/members/${id}`, owner, { role });
  const me = (await api<{ id: string }>("GET", "/auth/whoami", owner)).id;
  const say = (key: string, kb: string, text: string) => api("POST", "/ingest/sync", key, { agent_id: kb, text });

  const kb = await create("webshop");
  const [mira, jonas, lea] = [await person("Mira Koch"), await person("Jonas Falk"), await person("Lea Brandt")];
  await allow(kb, mira.id, "steward");
  await allow(kb, jonas.id, "editor");
  for (const text of KNOWN) await say(mira.api_key, kb, text);
  await api("PUT", `/reviews/mode?agent_id=${kb}`, mira.api_key, { mode: "contributors" });
  const claude = await agent(kb, "mcp-claude-code");
  const cursor = await agent(kb, "mcp-cursor");
  await say(claude.api_key, kb, "The newsletter goes out on Tuesdays.");
  await say(cursor.api_key, kb, "We deploy the shop with Fly.io instead of Heroku.");
  // An editor writes directly. What the wording does not settle becomes a question.
  await say(jonas.api_key, kb, "Refunds are paid within 5 days.");

  const work = await create("work");
  await allow(work, mira.id, "steward");
  await allow(work, jonas.id, "editor");
  await allow(work, lea.id, "reader");
  for (const name of ["mcp-claude-code", "mcp-cursor"]) await agent(work, name);
  await api("DELETE", `/agents/${work}/members/${me}`, owner); // whoever creates one is in it

  const drawn = await create("webshop");
  const visitor = await person("Lea Brandt");
  await allow(drawn, visitor.id, "steward");
  await api("POST", "/ingest/graph", owner, graphOf(drawn));
  world = { mira: mira.api_key, lea: visitor.api_key };
});

function graphOf(kb: string) {
  const things: Record<string, string> = {
    Webshop: "PROJECT", Checkout: "CONCEPT", Search: "CONCEPT", Newsletter: "CONCEPT", Refunds: "CONCEPT",
    Meilisearch: "PRODUCT", "Fly.io": "PRODUCT", Heroku: "PRODUCT", Figma: "PRODUCT", Stripe: "ORGANIZATION", DHL: "ORGANIZATION",
    "Lea Brandt": "PERSON", "Jonas Falk": "PERSON", "Mira Koch": "PERSON", "Warehouse Kiel": "LOCATION",
    "Order service": "TECHNOLOGY", PostgreSQL: "TECHNOLOGY", Redis: "TECHNOLOGY", "Support team": "TEAM", "Black Friday": "EVENT",
  };
  const facts: [string, string[]][] = [
    ["Search in the webshop runs on Meilisearch.", ["Search", "Meilisearch", "Webshop"]],
    ["We deploy the webshop with Fly.io instead of Heroku.", ["Webshop", "Fly.io", "Heroku"]],
    ["Lea Brandt owns the checkout of the webshop.", ["Lea Brandt", "Checkout", "Webshop"]],
    ["The checkout talks to Stripe.", ["Checkout", "Stripe"]],
    ["The order service of the webshop stores in PostgreSQL.", ["Order service", "PostgreSQL", "Webshop"]],
    ["The order service caches in Redis.", ["Order service", "Redis"]],
    ["Jonas Falk runs the warehouse in Kiel.", ["Jonas Falk", "Warehouse Kiel"]],
    ["DHL picks up in Kiel at 4 pm.", ["DHL", "Warehouse Kiel"]],
    ["Mira Koch writes the newsletter.", ["Mira Koch", "Newsletter"]],
    ["The newsletter goes out before Black Friday.", ["Newsletter", "Black Friday"]],
    ["The support team decides on refunds above 500 euros.", ["Support team", "Refunds"]],
    ["The designs are in Figma.", ["Figma"]],
  ];
  return {
    agent_id: kb,
    nodes: [
      ...Object.entries(things).map(([label, type]) => ({ id: label, label, type, properties: {} })),
      ...facts.map(([text]) => ({ id: text, label: text, description: text, type: "FACT", properties: {} })),
    ],
    edges: facts.flatMap(([text, about]) =>
      about.map((thing) => ({ source_id: text, target_id: thing, relation: "MENTIONS", properties: {} }))
    ),
  };
}

/** Playwright writes PNG. The browser can make WebP of it, which is a third as large. */
async function save(browser: Browser, what: Page | Locator, name: string, clip?: { x: number; y: number; width: number; height: number }) {
  const shot = "goto" in what ? what.screenshot({ animations: "disabled", clip }) : what.screenshot({ animations: "disabled" });
  const png = (await shot).toString("base64");
  const blank = await browser.newPage();
  const webp = await blank.evaluate(async (data) => {
    const image = new Image();
    image.src = `data:image/png;base64,${data}`;
    await image.decode();
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = [image.naturalWidth, image.naturalHeight];
    canvas.getContext("2d")!.drawImage(image, 0, 0);
    return canvas.toDataURL("image/webp", 0.9).split(",")[1];
  }, png);
  await blank.close();
  const file = path.join(IMAGES, name);
  writeFileSync(file, Buffer.from(webp, "base64"));
  expect(statSync(file).size, `${name} is too large for a page`).toBeLessThan(MOST_BYTES);
}

async function choose(page: Page, kbName: string) {
  await page.getByLabel("Knowledge base", { exact: true }).selectOption({ label: kbName });
}

async function openProposal(page: Page) {
  const proposal = page.getByRole("listitem").filter({ hasText: "Fly.io" });
  await proposal.getByRole("button", { name: /We deploy the shop with Fly\.io/ }).first().click();
  await proposal.getByLabel("We deploy the shop with Heroku.").check();
  return proposal;
}

test("a proposal, with what it replaces", async ({ page, browser }) => {
  await loginWithKey(page, world.mira);
  await page.goto("/reviews");
  await choose(page, "webshop");
  await openProposal(page);
  await page.mouse.move(1270, 790);
  await save(browser, page, "review.webp");
});

test("a contradiction", async ({ page, browser }) => {
  await loginWithKey(page, world.mira);
  await page.goto("/reviews");
  await choose(page, "webshop");
  const dispute = page.getByRole("listitem").filter({ hasText: "Refunds are paid within 5 days." });
  await dispute.getByRole("button", { name: /Refunds are paid within 5 days/ }).first().click();
  await expect(dispute.getByRole("button", { name: "Both are true" })).toBeVisible();
  await page.mouse.move(1270, 790);
  await save(browser, dispute, "review-contradiction.webp");
});

test("the same on a phone", async ({ browser }) => {
  const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true, colorScheme: "light" });
  const page = await phone.newPage();
  await loginWithKey(page, world.mira);
  await page.goto("/reviews");
  await choose(page, "webshop");
  const proposal = await openProposal(page);
  await proposal.scrollIntoViewIfNeeded();
  await save(browser, page, "review-phone.webp");
  await phone.close();
});

test("who may open an area", async ({ page, browser }) => {
  await loginWithKey(page, world.mira);
  await page.goto("/members");
  await choose(page, "work");
  await expect(page.getByLabel("Role for Jonas Falk")).toBeVisible();
  await save(browser, page, "members.webp");
});

test("the graph", async ({ page, browser }) => {
  await loginWithKey(page, world.lea);
  await page.goto("/studio");
  await expect(page.getByTestId("graph-names")).toHaveAttribute("data-settled", "true", { timeout: 60_000 });
  await page.waitForTimeout(1000);
  await save(browser, page, "graph.webp");
});

test("signing in", async ({ page, browser }) => {
  await page.goto("/login");
  await expect(page.getByLabel("API key")).toBeVisible();
  await save(browser, page, "sign-in.webp", { x: 320, y: 190, width: 640, height: 420 });
});
