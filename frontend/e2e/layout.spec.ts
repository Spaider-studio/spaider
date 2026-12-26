/**
 * Accessibility (axe) and layout at the widths people really use.
 *
 * axe findings of "serious" or "critical" impact fail the page they are on. KNOWN can
 * record a number of allowed kinds per page, so a finding that cannot be fixed yet stays
 * visible, but it starts empty.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { login } from "./rig";

const PAGES = ["/studio", "/multiverse", "/agents", "/reviews", "/synthesizer", "/members", "/sharing", "/learning", "/train", "/usage", "/audit", "/settings"];

// Findings recorded when the check was added. Fix the cause, then lower the number.
// Kinds of serious or critical finding allowed per page. Nothing is allowed: every page was
// brought to zero (low contrast, unnamed buttons, sliders and selects). A new finding fails.
const KNOWN: Record<string, number> = {};

for (const colorScheme of ["light", "dark"] as const) for (const route of PAGES) {
  test(`${route} has no serious accessibility findings beyond the recorded ones, in ${colorScheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    await login(page, "owner");
    await page.goto(route);
    await page.waitForLoadState("networkidle");

    const result = await new AxeBuilder({ page } as never).analyze();
    const serious = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    console.log(`AXE ${route}: ${serious.map((v) => `${v.id}(${v.nodes.length})`).join(", ") || "none"}`);

    expect(serious.length, serious.map((v) => v.id).join(", ")).toBeLessThanOrEqual(KNOWN[route] ?? 0);
  });
}

for (const width of [1440, 1024, 768, 375]) {
  test.describe(`at ${width}px`, () => {
    test.use({ viewport: { width, height: 800 } });

    for (const route of ["/agents", "/reviews", "/members", "/sharing", "/usage", "/audit", "/settings", "/train"]) {
      test(`${route} does not scroll sideways`, async ({ page }) => {
        await login(page, "owner");
        await page.goto(route);
        await page.waitForLoadState("networkidle");

        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        expect(overflow, "page is wider than the window by this many pixels").toBeLessThanOrEqual(1);
      });
    }
  });
}

test("a long knowledge base name does not break the header or the list", async ({ page }) => {
  await login(page, "owner");
  await page.goto("/members");
  const name = "rig-with-a-very-long-name-that-should-wrap-or-truncate-in-every-table-and-dropdown";
  await page.getByLabel("Knowledge base", { exact: true }).selectOption({ label: name });
  await expect(page.getByRole("list", { name: "Who has access" })).toBeVisible();

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
});

for (const width of [1440, 375]) {
  test(`a model that ends is announced on every kind of page at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await page.route("**/api/health", async (route) => {
      const response = await route.fetch();
      const model_ends = { model: "gpt-4o-mini", on: "2999-01-14", use: "gpt-6-luna", setting: "LLM_MODEL" };
      const trained_model_ends = { from: "gpt-4o-mini-2024-07-18", on: "2999-01-14" };
      await route.fulfill({ response, json: { ...(await response.json()), model_ends, trained_model_ends } });
    });
    await login(page, "owner");
    for (const path of ["/studio", "/agents", "/train"]) {
      await page.goto(path);
      await expect(page.getByText("spaider model gpt-6-luna")).toBeVisible();
      await expect(page.getByText("spaider finetune rollback <knowledge base>")).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow).toBeLessThanOrEqual(1);
    }
  });
}

test("the Studio follows the device from light to dark, and so does the graph", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await login(page, "owner");
  await page.goto("/studio");
  await page.getByRole("button", { name: "2D" }).click();
  await expect(page.getByTestId("graph-names")).toHaveAttribute("data-settled", "true", { timeout: 30_000 });
  const colors = () =>
    page.evaluate(() => {
      const under = (element: Element) => getComputedStyle(element).backgroundColor;
      return { page: under(document.body), graph: under(document.querySelector("canvas")!) };
    });
  const light = await colors();
  expect(light.graph).toBe(light.page);

  await page.emulateMedia({ colorScheme: "dark" });
  await expect.poll(async () => (await colors()).graph).not.toBe(light.graph);
  const dark = await colors();
  expect(dark.graph).toBe(dark.page);
});

test("on a phone everything that is not on the bar is behind More", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 760 });
  await login(page, "owner");
  await page.goto("/reviews");
  await page.getByRole("button", { name: "More" }).click();
  await page.getByRole("link", { name: "Settings" }).click();
  await expect(page).toHaveURL(/\/settings\/?$/);
  await expect(page.getByRole("link", { name: "Settings" })).toBeHidden();
});

test("on a phone the memory page asks first, and shows the picture on request", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 760 });
  await login(page, "owner");
  await page.goto("/studio");
  await expect(page.getByPlaceholder("What do you want to know?")).toBeInViewport({ ratio: 1 });
  await page.getByRole("button", { name: "Picture" }).click();
  await expect(page.getByPlaceholder("What do you want to know?")).toBeHidden();
  const canvas = await page.locator("canvas").first().boundingBox();
  expect(canvas!.width).toBeGreaterThan(290);
  const legend = await page.getByLabel("What the colors mean").boundingBox();
  expect(legend!.x + legend!.width).toBeLessThanOrEqual(376);
  expect(legend!.width).toBeGreaterThan(200);
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/p-picture.png` });
  await page.getByRole("button", { name: "Ask and add" }).click();
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/p-ask.png` });
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1);
});
