import { expect, test } from "@playwright/test";
import { api, login, restartApi, rig } from "./rig";

test("the live feed comes back by itself after the API restarts", async ({ page }) => {
  test.setTimeout(150_000);
  await login(page, "owner");
  await page.goto("/studio");
  // Not the text inside the feed: that is only there until the first event arrives.
  const connected = page.getByRole("img", { name: "Connected", exact: true });
  await expect(connected).toBeVisible({ timeout: 20_000 });

  // The stream drops, then reconnects with a new ticket, with no reload.
  await Promise.all([expect(page.getByRole("img", { name: "Not connected" })).toBeVisible({ timeout: 30_000 }), restartApi()]);
  await expect(connected).toBeVisible({ timeout: 90_000 });
});

// The Studio's own server compresses what it passes on, and a compressed stream arrives when it is over.
test("what happens in the memory shows in the live feed at once", async ({ page }) => {
  await login(page, "owner");
  await page.goto("/studio");
  await expect(page.getByRole("img", { name: "Connected", exact: true })).toBeVisible({ timeout: 20_000 });

  const question = { question: "Who owns the Beta Vault?", agent_id: rig().kbs["rig-beta"] };
  await api("POST", "/query", rig().keys.owner, question);

  await expect(page.getByText("[PHR]")).toBeVisible({ timeout: 5_000 });
});

test("an answer is passed on word by word, not compressed", async () => {
  const { keys, kbs } = rig();
  const response = await fetch(`${process.env.RIG_STUDIO}/api/v1/query/stream`, {
    method: "POST",
    headers: { "X-Api-Key": keys.owner, "Content-Type": "application/json", "Accept-Encoding": "gzip" },
    body: JSON.stringify({ question: "Who owns the Beta Vault?", agent_id: kbs["rig-beta"] }),
  });
  expect(response.status).toBe(200);
  expect(response.headers.get("content-encoding")).toBeNull();
  expect(await response.text()).toContain("[DONE]");
});
