import { describe, expect, it } from "vitest";
import { formatAge, formatCount } from "./utils";

describe("formatAge", () => {
  const now = Date.parse("2026-12-23T12:00:00Z");

  it.each([
    ["2026-12-23T11:59:30Z", "just now"],
    // A clock that runs ahead must not say "-1 min ago".
    ["2026-12-23T12:00:20Z", "just now"],
    ["2026-12-23T11:15:00Z", "45 min ago"],
    ["2026-12-23T09:30:00Z", "2 h ago"],
    ["2026-12-20T12:00:00Z", "3 d ago"],
  ])("%s is %s", (date, text) => expect(formatAge(date, now)).toBe(text));

  it("gives the date for anything older than a week", () => {
    expect(formatAge("2026-11-02T12:00:00Z", now)).toContain("2026");
  });
});

describe("formatCount", () => {
  it("writes numbers like the English texts around them, whatever the machine is set to", () => {
    expect(formatCount(5000)).toBe("5,000");
  });
});
