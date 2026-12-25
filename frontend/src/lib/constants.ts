/** The values are in globals.css, for light and for dark. */
export const NODE_TYPE_COLORS: Record<string, string> = {
  PERSON: "var(--type-person)",
  ORGANIZATION: "var(--type-organization)",
  LOCATION: "var(--type-location)",
  CONCEPT: "var(--type-concept)",
  EVENT: "var(--type-event)",
  PRODUCT: "var(--type-product)",
  TECHNOLOGY: "var(--type-technology)",
  DATE: "var(--type-date)",
  METRIC: "var(--type-metric)",
  DOCUMENT: "var(--type-document)",
  TEAM: "var(--type-team)",
  ROLE: "var(--type-role)",
  PROJECT: "var(--type-project)",
  FACT: "var(--type-fact)",
  OTHER: "var(--type-other)",
};

export const NODE_TYPE_LABELS: Record<string, string> = {
  PERSON: "Person",
  ORGANIZATION: "Organization",
  LOCATION: "Location",
  CONCEPT: "Concept",
  EVENT: "Event",
  PRODUCT: "Product",
  TECHNOLOGY: "Technology",
  DATE: "Date",
  METRIC: "Metric",
  DOCUMENT: "Document",
  TEAM: "Team",
  ROLE: "Role",
  PROJECT: "Project",
  FACT: "Fact",
  OTHER: "Other",
};



export const GRAPH_MAX_NODES = 500;

/**
 * Where the browser reaches the backend API directly. Most calls go through the
 * Studio's own proxy, but uploads, exports and long LLM calls do not (the proxy
 * cuts them off), so they need an address.
 *
 * Set NEXT_PUBLIC_BACKEND_URL when the Studio is built if the API is somewhere
 * else. Without it the address follows the host the Studio was opened on, so
 * opening it as 127.0.0.1 or from another machine keeps working. The API must
 * allow the Studio's origin (CORS_ORIGINS).
 */
export function backendUrl(
  configured: string | undefined = process.env.NEXT_PUBLIC_BACKEND_URL,
  where: Pick<Location, "protocol" | "hostname"> | undefined = typeof window !== "undefined"
    ? window.location
    : undefined
): string {
  if (configured) return configured;
  if (where) return `${where.protocol}//${where.hostname}:8000/api/v1`;
  return "http://localhost:8000/api/v1";
}

export const PERMISSIONS = ["read", "write", "query", "admin"] as const;
export type Permission = (typeof PERMISSIONS)[number];

export const SYNTHESIS_STRATEGIES = [
  {
    id: "factual_qa",
    label: "Factual Q&A",
    description:
      "Generate question-answer pairs grounded in factual knowledge nodes.",
  },
  {
    id: "reasoning_chains",
    label: "Reasoning Chains",
    description:
      "Multi-hop reasoning paths through graph relationships for chain-of-thought training.",
  },
  {
    id: "relation_extraction",
    label: "Relation Extraction",
    description:
      "Extract and format entity-relation-entity triples for structured learning.",
  },
] as const;

export const OUTPUT_FORMATS = [
  { id: "openai", label: "OpenAI (messages)" },
  { id: "alpaca", label: "Alpaca (instruction, input, output)" },
  { id: "sharegpt", label: "ShareGPT (conversations)" },
] as const;
