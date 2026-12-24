import { expect, test } from "@playwright/test";
import { login, restartApi } from "./rig";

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
