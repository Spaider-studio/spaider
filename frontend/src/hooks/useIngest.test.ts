import { describe, expect, it } from "vitest";
import { isHeld } from "./useIngest";

describe("isHeld", () => {
  it("tells an upload that waits for review from one without content", () => {
    expect(isHeld({ status: "pending_review" })).toBe(true);
    expect(isHeld({ status: "ok" })).toBe(false);
    expect(isHeld({})).toBe(false);
  });
});
