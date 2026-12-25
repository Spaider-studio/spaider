/** The graph pages: do they show what is there, say what they cannot show, and stop when they are left? */
import { expect, test, type Page } from "@playwright/test";
import { api, login, rig } from "./rig";

type Graph = { nodes: { label: string; type: string }[]; node_count: number; edge_count: number };

async function openStudio(page: Page, kbName: string) {
  await page.goto("/agents");
  await page.getByLabel("Knowledge base", { exact: true }).selectOption({ label: kbName });
  await page.getByRole("navigation", { name: "Menu" }).getByRole("link", { name: "Memory", exact: true }).click();
  await expect(page.getByPlaceholder("Find by name")).toBeVisible();
}
const toolbar = (page: Page) => page.locator("div", { has: page.getByText("connections", { exact: true }) }).last();

test("search and type filters work on the types that are in the data", async ({ page }) => {
  const { keys, kbs } = rig();
  const graph = await api<Graph>("GET", `/graph?agent_id=${kbs["rig-alpha"]}`, keys.owner);
  const fact = graph.nodes.find((node) => node.type === "FACT")!;
  const wanted = fact.label.slice(0, 24);
  const matching = graph.nodes.filter((node) => node.label.toLowerCase().includes(wanted.toLowerCase())).length;
  const facts = graph.nodes.filter((node) => node.type === "FACT").length;
  await login(page, "owner");
  await openStudio(page, "rig-alpha");
  await expect(toolbar(page)).toContainText(`${graph.node_count}things/${graph.edge_count}connections`);

  await page.getByPlaceholder("Find by name").fill(wanted);
  await expect(toolbar(page)).toContainText(`${matching}things`);
  await page.getByPlaceholder("Find by name").fill("zzzz-no-such-thing");
  await expect(page.getByText("Nothing matches the filters")).toBeVisible();
  await page.getByRole("button", { name: "Show everything" }).click();
  await expect(toolbar(page)).toContainText(`${graph.node_count}things`);

  await expect(page.getByRole("button", { name: "PERSON", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "FACT", exact: true }).click();
  await expect(toolbar(page)).toContainText(`${graph.node_count - facts}things`);
});

test("the button that asks is not cut off by the panel", async ({ page }) => {
  await login(page, "owner");
  await openStudio(page, "rig-alpha");
  const button = await page.getByRole("button", { name: "Ask", exact: true }).boundingBox();
  const heading = await page.getByPlaceholder("Paste text, articles").boundingBox();
  // Both end where the padding of the panel begins.
  expect(button!.x + button!.width).toBeLessThanOrEqual(heading!.x + heading!.width + 1);
});

test("the numbers beside each other are the same numbers", async ({ page }) => {
  const { keys, kbs } = rig();
  // One of its facts was replaced.
  const graph = await api<Graph>("GET", `/graph?agent_id=${kbs["rig-beta"]}`, keys.owner);
  await login(page, "owner");
  await openStudio(page, "rig-beta");
  await expect(toolbar(page)).toContainText(`${graph.node_count}things/${graph.edge_count}connections`);
  const stats = page.locator("div", { has: page.getByRole("heading", { name: "In numbers" }) }).last();
  await expect(stats).toContainText(`${graph.node_count}Things`);
  await expect(stats).toContainText(`${graph.edge_count}Connections`);

  await page.goto("/multiverse");
  const footer = page.getByText(/^All knowledge bases · \d/);
  await expect(footer).not.toContainText("· 0 things"); // still loading
  const [nodes, edges] = (await footer.innerText()).match(/[\d,]+(?= (?:things|connections))/g)!;
  await expect(page.getByText(`${nodes}things`).or(page.getByText(`${nodes} things`)).first()).toBeVisible();
  expect(Number(nodes)).toBeGreaterThanOrEqual(graph.node_count);
  expect(Number(edges)).toBeGreaterThanOrEqual(graph.edge_count);
});

test("nothing keeps drawing after the graph pages are left", async ({ page }) => {
  await page.addInitScript(() => {
    const original = window.requestAnimationFrame.bind(window);
    (window as unknown as { frames: number }).frames = 0;
    window.requestAnimationFrame = (callback) => {
      (window as unknown as { frames: number }).frames += 1;
      return original(callback);
    };
  });
  const framesInTwoSeconds = async () => {
    await page.waitForTimeout(1_000); // the last page fades out
    const count = () => page.evaluate(() => (window as unknown as { frames: number }).frames);
    const before = await count();
    await page.waitForTimeout(2_000);
    return (await count()) - before;
  };
  await login(page, "owner");
  const menu = page.getByRole("navigation", { name: "Menu" });
  for (const graphPage of ["Memory", "All knowledge bases", "Memory"]) {
    if (graphPage !== "Memory") await menu.getByRole("button", { name: "Advanced" }).click();
    await menu.getByRole("link", { name: graphPage, exact: true }).click();
    await expect(page.locator("canvas").first()).toBeVisible({ timeout: 20_000 });
    await page.waitForTimeout(500);
    await menu.getByRole("link", { name: "Settings" }).click();
    await expect(page).toHaveURL(/\/settings\/?$/);
  }

  expect(await framesInTwoSeconds()).toBeLessThan(10);
});

test("someone who may not see everything starts with their own knowledge base", async ({ page }) => {
  await login(page, "reader");
  await expect(page.getByRole("button", { name: "rig-alpha" })).toBeVisible();
  await expect(page.getByText("The graph could not be loaded")).toHaveCount(0);
  await expect(page.locator('a[href="/multiverse"]')).toHaveCount(0);
  await expect(page.getByText(/You can read here, but not add knowledge/)).toBeVisible();

  // Reached by its address, a page says why it stays empty instead of claiming that there is nothing.
  await page.goto("/multiverse");
  await expect(page.getByRole("note")).toContainText("Only administrators");
  await expect(page.getByText("No knowledge bases yet.")).toHaveCount(0);
  await page.goto("/members");
  await expect(page.getByRole("note")).toContainText("Only stewards of this knowledge base");
  await expect(page.getByText("Nobody has a role on this knowledge base yet.")).toHaveCount(0);
});

/** Two groups, and one node on its own, which used to drift out of the picture. */
async function webshop(): Promise<string> {
  const owner = rig().keys.owner;
  const name = `webshop ${Date.now()}`;
  const { agent } = await api<{ agent: { id: string } }>("POST", "/agents", owner, { name });
  const things = [["Webshop", "PROJECT"], ["Meilisearch", "PRODUCT"], ["Fly.io", "PRODUCT"], ["Lea Brandt", "PERSON"], ["Newsletter", "CONCEPT"], ["Mira Koch", "PERSON"], ["Porto office", "LOCATION"]];
  const facts: [string, string[]][] = [
    ["The webshop uses Meilisearch.", ["Webshop", "Meilisearch"]], ["We deploy the webshop with Fly.io.", ["Webshop", "Fly.io"]],
    ["Lea Brandt owns the webshop.", ["Lea Brandt", "Webshop"]], ["Mira Koch writes the newsletter.", ["Mira Koch", "Newsletter"]],
  ];
  await api("POST", "/ingest/graph", owner, {
    agent_id: agent.id,
    nodes: [
      ...things.map(([label, type]) => ({ id: label, label, type, properties: {} })),
      ...facts.map(([text]) => ({ id: text, label: text, description: text, type: "FACT", properties: {} })),
    ],
    edges: facts.flatMap(([text, about]) => about.map((thing) => ({ source_id: text, target_id: thing, relation: "MENTIONS", properties: {} }))),
  });
  return name;
}

for (const view of ["3D", "2D"]) {
  test(`every node is in the free part of the picture, and things have names, in ${view}`, async ({ page }) => {
    const name = await webshop();
    await page.setViewportSize({ width: 1280, height: 800 });
    await login(page, "owner");
    await openStudio(page, name);
    if (view === "2D") await page.getByRole("button", { name: "2D", exact: true }).click();
    const names = page.getByTestId("graph-names");

    // Not only once it has settled: it is never out of the picture.
    await expect(names).toHaveAttribute("data-in-view", "11", { timeout: 20_000 });
    await expect(names).toHaveAttribute("data-settled", "true", { timeout: 40_000 });
    await expect(names).toHaveAttribute("data-in-view", "11");
    expect((await names.locator("span").allInnerTexts()).sort()).toEqual(["Fly.io", "Lea Brandt", "Meilisearch", "Mira Koch", "Newsletter", "Porto office", "Webshop"]);
    await expect(page.getByRole("list", { name: "What the colors mean" }).getByRole("listitem")).toHaveText(["Fact", "Person", "Product", "Concept", "Location", "Project"]);

    // Whoever takes the camera keeps it.
    const canvas = page.locator("canvas").first();
    await canvas.hover({ position: { x: 700, y: 300 } });
    for (let i = 0; i < 12; i++) await page.mouse.wheel(0, -300);
    await expect(names).not.toHaveAttribute("data-in-view", "11");
    await page.waitForTimeout(1500);
    await expect(names).not.toHaveAttribute("data-in-view", "11");

    // Something else to look at is fitted again.
    await page.getByRole("button", { name: "FACT", exact: true }).click();
    await expect(names).toHaveAttribute("data-nodes", "7");
    await expect(names).toHaveAttribute("data-in-view", "7");
  });
}
