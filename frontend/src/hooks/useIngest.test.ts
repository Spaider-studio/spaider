import { describe, expect, it } from "vitest";
import { nothingAdded } from "./useIngest";

describe("nothingAdded", () => {
  it("says when an upload waits for review instead of reporting no content", () => {
    const held = { status: "pending_review", proposal_id: "3f2a91c0de" };
    expect(nothingAdded(held, "No entities found.")).toContain("3f2a91c0de");
    expect(nothingAdded({ status: "ok" }, "No entities found.")).toBe("No entities found.");
  });
});
