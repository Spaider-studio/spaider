import { describe, expect, it } from "vitest";
import { resultOf, scheduleText } from "./sleep";

describe("what a sleep step did", () => {
  it("is said in words", () => {
    expect(resultOf({ status: "ok", ms: 3, candidates: 1200, extracted: 2, failed: 0, outage: false })).toBe(
      "1,200 notes read, 2 turned into facts, 0 failed"
    );
    expect(resultOf({ status: "ok", ms: 3, trained: true, examples: 40, accuracy: 0.75 })).toBe("learned, 40 examples, 75% right");
    expect(resultOf({ status: "ok", ms: 3, trained: false, examples: 0, accuracy: null })).toBe("0 examples");
    expect(resultOf({ status: "failed", ms: 3, error: "KeyError" })).toBe("error: KeyError");
    expect(resultOf({ status: "ok", ms: 3 })).toBe("nothing to do");
  });
});

describe("when it sleeps", () => {
  const now = Date.parse("2026-01-02T12:00:00Z");

  it("says how often and when next", () => {
    expect(scheduleText({ interval_hours: 0, last_consolidated_at: null }, now)).toBe("It does not sleep by itself.");
    expect(scheduleText({ interval_hours: 24, last_consolidated_at: "2026-01-02T00:00:00Z" }, now)).toMatch(/^It sleeps every day, next Jan [23], 2026/);
  });

  it("does not promise a time that is over", () => {
    expect(scheduleText({ interval_hours: 6, last_consolidated_at: "2026-01-01T00:00:00Z" }, now)).toBe("It sleeps every 6 hours, next in a few minutes.");
    expect(scheduleText({ interval_hours: 1, last_consolidated_at: null }, now)).toBe("It sleeps every hour, next in a few minutes.");
  });
});
