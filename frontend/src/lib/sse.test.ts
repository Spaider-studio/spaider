import { describe, expect, it } from "vitest";
import { eventReader } from "./sse";

/** What the API sends for these pieces of an answer. */
const TOKENS = ["First line.", "\n\n", "- item one\n", "- item two", "\n\nSecond paragraph", " ends."];
const wire = TOKENS.map((token) => token.split("\n").map((line) => `data: ${line}\n`).join("") + "\n").join("");

describe("eventReader", () => {
  it.each([1, 2, 7, 1000])("keeps every line break and space, %i characters at a time", (size) => {
    const read = eventReader();
    let answer = "";
    for (let i = 0; i < wire.length; i += size) {
      for (const { data } of read(wire.slice(i, i + size))) answer += data;
    }

    expect(answer).toBe("First line.\n\n- item one\n- item two\n\nSecond paragraph ends.");
  });

  it("tells the kinds of events apart, and holds back one that is not complete", () => {
    const read = eventReader();

    expect(read('event: meta\ndata: {"query_id": "q: 1"}\n\ndata: [DO')).toEqual([{ event: "meta", data: '{"query_id": "q: 1"}' }]);
    expect(read("NE]\n\n")).toEqual([{ event: "message", data: "[DONE]" }]);
  });
});
