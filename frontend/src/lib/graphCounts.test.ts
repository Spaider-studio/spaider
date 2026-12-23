import { describe, expect, it } from "vitest";
import { countKnowledge } from "./graphCounts";

describe("countKnowledge", () => {
  it("leaves out what is only drawn: knowledge bases and the lines to them", () => {
    const nodes = [{ type: "FACT" }, { type: "PERSON" }, { type: "agent_core" }] as never;
    const edges = [{ relation: "MENTIONS" }, { relation: "BELONGS_TO_AGENT" }, { relation: "SHARES_KNOWLEDGE_WITH" }] as never;

    expect(countKnowledge(nodes, edges)).toEqual({ nodes: 2, edges: 1 });
  });
});
