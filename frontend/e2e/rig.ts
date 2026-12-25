import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { expect, type Page } from "@playwright/test";

// The Studio of the rig in its own server, or as plain files that the rig's API serves.
const RIG_STUDIOS = ["http://localhost:13000", "http://localhost:18000"];
const STUDIO = process.env.RIG_STUDIO ?? RIG_STUDIOS[0];
const RIG = path.resolve(__dirname, "../../backend/tests/rig");
const KEYS_FILE = path.join(RIG, ".rig-keys.json");
// There while small.py runs, which starts the API as a plain process.
const CONTROL = path.join(RIG, ".rig-control");

export type Rig = {
  keys: Record<string, string>;
  kbs: Record<string, string>;
};

/** Keys and KB ids written by backend/tests/rig/seed.py. Never printed. */
export function rig(): Rig {
  return JSON.parse(readFileSync(KEYS_FILE, "utf-8")) as Rig;
}

/** What a test run saw that it should not have. */
export type Watch = {
  consoleErrors: string[];
  failedRequests: string[];
  apiRequests: string[];
};

/**
 * Reports exceptions that a page did not catch.
 *
 * WebKit also reports the parts of a page that were still loading when the test left it for the next one. Parts that
 * are really missing show in Chromium, which runs the same tests in every pull request.
 */
export function onUncaught(page: Page, report: (message: string) => void): void {
  const webkit = page.context().browser()?.browserType().name() === "webkit";
  page.on("pageerror", (error) => {
    if (!(webkit && error.message.startsWith("ChunkLoadError"))) report(error.message);
  });
}

/** Records console errors, 4xx/5xx API answers and every API request of a page. */
export function watch(page: Page): Watch {
  const seen: Watch = { consoleErrors: [], failedRequests: [], apiRequests: [] };
  page.on("console", (message) => {
    if (message.type() === "error") seen.consoleErrors.push(message.text());
  });
  onUncaught(page, (message) => seen.consoleErrors.push(`pageerror: ${message}`));
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (!url.pathname.startsWith("/api/") && !url.port.startsWith("18")) return;
    seen.apiRequests.push(`${response.request().method()} ${url.pathname}`);
    if (response.status() >= 400) {
      seen.failedRequests.push(`${response.status()} ${response.request().method()} ${url.pathname}`);
    }
  });
  return seen;
}

/** Signs in through the real login form with one of the seeded keys. */
export async function login(page: Page, who: string): Promise<void> {
  await loginWithKey(page, rig().keys[who]);
}

/** The same for a person a test created itself. */
export async function loginWithKey(page: Page, key: string): Promise<void> {
  if (!RIG_STUDIOS.includes(STUDIO)) throw new Error(`refusing to drive ${STUDIO}: it is not the test rig`);
  await page.goto("/login");
  await page.getByLabel("API key").fill(key);
  await page.getByRole("button", { name: "Sign in" }).click();
  // What waits for them, else the memory, or the first steps while it is empty.
  await expect(page).toHaveURL(/\/(reviews|studio|start)\/?$/);
}

/** Calls the rig's API directly, to set up what a test is about. */
export async function api<T>(method: string, path: string, key: string, body?: unknown): Promise<T> {
  const response = await fetch(`${STUDIO}/api/v1${path}`, {
    method,
    headers: { "X-Api-Key": key, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`${method} ${path}: ${response.status} ${(await response.text()).slice(0, 200)}`);
  return (await response.json()) as T;
}

/** Opens a page and waits until the menu knows how many reviews wait. While it asks, it does not ask again. */
export async function openCounted(page: Page, route: string): Promise<void> {
  await page.goto("about:blank"); // or an answer to the page before would be taken for this one's
  const counted = page.waitForResponse((response) => response.url().endsWith("/reviews/count"));
  await page.goto(route);
  await (await counted).finished();
}

/** Someone comes back to the tab, so the menu asks for the number of reviews again. */
export async function comeBack(page: Page): Promise<void> {
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
}

/** Restarts the API of the rig: the process of small.py, or the container inside the whole rig. It can reach no other. */
export async function restartApi(): Promise<void> {
  if (!existsSync(CONTROL)) {
    execFileSync("docker", ["exec", "spaider-rig", "docker", "restart", "spaider-backend-api"]);
    return;
  }
  writeFileSync(CONTROL, "api");
  await expect.poll(() => readFileSync(CONTROL, "utf-8"), { message: "small.py restarts it", timeout: 30_000 }).toBe("");
}
