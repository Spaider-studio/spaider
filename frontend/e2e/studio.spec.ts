/** The graph pages: do they show what is there, say what they cannot show, and stop when they are left? */
import { expect, test, type Page } from "@playwright/test";
import { api, login, rig } from "./rig";

type Graph = { nodes: { label: string; type: string }[]; node_count: number; edge_count: number };

async function openStudio(page: Page, kbName: string) {
  await page.goto("/agents");
  await page.getByLabel("Knowledge base", { exact: true }).selectOption({ label: kbName });
  await page.getByRole("navigation").getByRole("link", { name: "Neural Studio" }).click();
  await expect(page.getByPlaceholder("Search nodes...")).toBeVisible();
}
const toolbar = (page: Page) => page.locator("div", { has: page.getByText("edges", { exact: true }) }).last();

test("search and type filters work on the types that are in the data", async ({ page }) => {
  const { keys, kbs } = rig();
  const graph = await api<Graph>("GET", `/graph?agent_id=${kbs["rig-alpha"]}`, keys.owner);
  const fact = graph.nodes.find((node) => node.type === "FACT")!;
  const wanted = fact.label.slice(0, 24);
  const matching = graph.nodes.filter((node) => node.label.toLowerCase().includes(wanted.toLowerCase())).length;
  const facts = graph.nodes.filter((node) => node.type === "FACT").length;
  await login(page, "owner");
  await openStudio(page, "rig-alpha");
  await expect(toolbar(page)).toContainText(`${graph.node_count}nodes/${graph.edge_count}edges`);

  await page.getByPlaceholder("Search nodes...").fill(wanted);
  await expect(toolbar(page)).toContainText(`${matching}nodes`);
  await page.getByPlaceholder("Search nodes...").fill("zzzz-no-such-thing");
  await expect(page.getByText("Nothing matches the filters")).toBeVisible();
  await page.getByRole("button", { name: "Show everything" }).click();
  await expect(toolbar(page)).toContainText(`${graph.node_count}nodes`);

  await expect(page.getByRole("button", { name: "PERSON", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "FACT", exact: true }).click();
  await expect(toolbar(page)).toContainText(`${graph.node_count - facts}nodes`);
});

test("the numbers beside each other are the same numbers", async ({ page }) => {
  const { keys, kbs } = rig();
  // One of its facts was replaced.
  const graph = await api<Graph>("GET", `/graph?agent_id=${kbs["rig-beta"]}`, keys.owner);
  await login(page, "owner");
  await openStudio(page, "rig-beta");
  await expect(toolbar(page)).toContainText(`${graph.node_count}nodes/${graph.edge_count}edges`);
  const stats = page.locator("div", { has: page.getByRole("heading", { name: "Graph Stats" }) }).last();
  await expect(stats).toContainText(`${graph.node_count}Nodes`);
  await expect(stats).toContainText(`${graph.edge_count}Edges`);

  await page.goto("/multiverse");
  const footer = page.getByText(/^Neural Multiverse · \d/);
  await expect(footer).not.toContainText("· 0 nodes"); // still loading
  const [nodes, edges] = (await footer.innerText()).match(/[\d,]+(?= (?:nodes|edges))/g)!;
  await expect(page.getByText(`${nodes}nodes`).or(page.getByText(`${nodes} nodes`)).first()).toBeVisible();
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
  const menu = page.getByRole("navigation");
  for (const graphPage of ["Neural Studio", "Multiverse", "Neural Studio"]) {
    await menu.getByRole("link", { name: graphPage }).click();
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
  await expect(page.getByText("No agents yet.")).toHaveCount(0);
  await page.goto("/members");
  await expect(page.getByRole("note")).toContainText("Only stewards of this knowledge base");
  await expect(page.getByText("Nobody has a role on this knowledge base yet.")).toHaveCount(0);
});
