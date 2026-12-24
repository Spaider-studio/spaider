import { describe, expect, it } from "vitest";
import { countKnowledge, totalKnowledge } from "./graphCounts";

describe("countKnowledge", () => {
  it("leaves out what is only drawn: knowledge bases and the lines to them", () => {
    const nodes = [{ type: "FACT" }, { type: "PERSON" }, { type: "agent_core" }] as never;
    const edges = [{ relation: "MENTIONS" }, { relation: "BELONGS_TO_AGENT" }, { relation: "SHARES_KNOWLEDGE_WITH" }] as never;

    expect(countKnowledge(nodes, edges)).toEqual({ nodes: 2, edges: 1 });
  });
});

describe("totalKnowledge", () => {
  it("adds up what the server says about each knowledge base, not what was sent", () => {
    const base = (node_count: number, edge_count: number) => ({ type: "agent_core", properties: { node_count, edge_count } });

    expect(totalKnowledge([base(65, 172), { type: "FACT", properties: {} }, base(0, 0)] as never)).toEqual({ nodes: 65, edges: 172 });
  });

  it("knows nothing without them, as in the graph of a single knowledge base", () => {
    expect(totalKnowledge([{ type: "FACT", properties: { node_count: 3 } }, { type: "agent_core", properties: {} }] as never)).toBeNull();
  });
});
