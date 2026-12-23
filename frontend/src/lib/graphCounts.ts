import type { GraphEdge, GraphNode } from "./types";

/** The dot of a knowledge base in the overview. It is drawn like a node, but nobody wrote it. */
export const isKnowledgeBase = (node: Pick<GraphNode, "type">) => (node.type as string) === "agent_core";

const DRAWN_ONLY = new Set(["BELONGS_TO_AGENT", "SHARES_KNOWLEDGE_WITH"]);

/** What counts as knowledge, so that every number on the screen means the same. */
export function countKnowledge(nodes: GraphNode[], edges: GraphEdge[]): { nodes: number; edges: number } {
  return {
    nodes: nodes.filter((node) => !isKnowledgeBase(node)).length,
    edges: edges.filter((edge) => !DRAWN_ONLY.has(edge.relation)).length,
  };
}
