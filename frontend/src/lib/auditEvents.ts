/** What the audit log records, in words. A type that is not listed here is shown with its own name. */
const LABELS: Record<string, string> = {
  ingest_received: "Text received",
  ingest_queued: "Text queued",
  graph_mutation: "Graph changed",
  ingest_completed: "Knowledge stored",
  ingest_failed: "Text could not be stored",
  query_received: "Question received",
  query_answered: "Question answered",
  query_failed: "Question failed",
  memory_searched: "Memory searched",
  note_stored: "Note stored",
  fact_disputed: "Contradiction found",
  review_opened: "Statement waits for review",
  review_accepted: "Statement approved",
  review_rejected: "Statement rejected",
  review_kept_both: "Both statements kept",
  review_reverted: "Decision undone",
  review_erased: "Reviewed text deleted",
  review_mode_changed: "Review setting changed",
  node_deleted: "Entry deleted",
  kb_purged: "Knowledge base erased",
  kb_imported: "Knowledge base imported",
  grant_requested: "Access requested",
  grant_approved: "Access granted",
  grant_denied: "Access denied",
  grant_revoked: "Access ended",
  kpr_opened: "Knowledge PR opened",
  kpr_applied: "Knowledge PR applied",
  kpr_rejected: "Knowledge PR rejected",
  kpr_reverted: "Knowledge PR reverted",
};

export function eventLabel(type: string): string {
  const words = type.replaceAll("_", " ");
  return LABELS[type] ?? (words.charAt(0).toUpperCase() + words.slice(1) || "Event");
}

export type EventKind = "write" | "ask" | "decide" | "failed" | "other";

/** What an event is about, for its icon and colour. */
export function eventKind(type: string): EventKind {
  if (type.endsWith("_failed")) return "failed";
  if (type.startsWith("ingest_") || type === "graph_mutation" || type === "note_stored") return "write";
  if (type.startsWith("query_") || type === "memory_searched") return "ask";
  return type in LABELS ? "decide" : "other";
}
