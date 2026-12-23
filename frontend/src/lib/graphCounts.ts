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

/**
 * How much knowledge there is in these knowledge bases, also what was not sent.
 * The server says it on the dot of each one. `null` if there are none here.
 */
export function totalKnowledge(nodes: GraphNode[]): { nodes: number; edges: number } | null {
  const bases = nodes.filter((node) => isKnowledgeBase(node) && typeof node.properties?.node_count === "number");
  if (bases.length === 0) return null;
  const sum = (name: string) => bases.reduce((total, base) => total + Number(base.properties?.[name] ?? 0), 0);
  return { nodes: sum("node_count"), edges: sum("edge_count") };
}
