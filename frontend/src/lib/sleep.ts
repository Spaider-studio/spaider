import type { ConsolidationConfig, SleepPass } from "@/lib/api";
import { formatCount } from "@/lib/utils";

/** The steps of a sleep cycle, in words. */
export const PASSES: Record<string, { label: string; does: string }> = {
  extract: { label: "Notes to facts", does: "Reads quick notes and stores the facts in them." },
  contradictions: { label: "Contradictions", does: "Looks for facts that a later one replaced." },
  fusion: { label: "Duplicates", does: "Merges entries that mean the same thing." },
  decay: { label: "Fading", does: "Lowers the weight of what has not been used." },
  archive: { label: "Archive", does: "Puts away what has been idle for long and is hardly connected." },
  prune: { label: "Loose ends", does: "Removes entries that nothing refers to." },
  lessons: { label: "Lessons", does: "Writes a lesson for each answer that was judged wrong." },
  skills: { label: "Skills", does: "Writes a guide for questions that keep coming back." },
  compaction: { label: "Summaries", does: "Folds old notes into summaries." },
  ranker: { label: "Search order", does: "Learns from feedback what to list first." },
};

const WORDS: Record<string, string> = {
  nodes: "entries faded",
  edges: "relations faded",
  checked: "facts checked",
  superseded: "replaced",
  candidates: "notes read",
  extracted: "turned into facts",
  episodes_compacted: "notes folded",
  questions: "questions read",
  examples: "examples",
};

/** What a step did: "3 notes read, 2 turned into facts". */
export function resultOf({ status: _status, ms: _ms, ...result }: SleepPass): string {
  const said = Object.entries(result).flatMap(([key, value]) => {
    if (value === null || value === false) return [];
    if (key === "trained") return ["learned"];
    if (key === "outage") return ["stopped, because the language model did not answer"];
    if (key === "accuracy") return [`${Math.round(Number(value) * 100)}% right`];
    if (typeof value === "number") return [`${formatCount(value)} ${WORDS[key] ?? key.replaceAll("_", " ")}`];
    return [key === "skipped" ? `skipped: ${String(value)}` : `${key.replaceAll("_", " ")}: ${String(value)}`];
  });
  return said.join(", ") || "nothing to do";
}

const EVERY: Record<number, string> = { 1: "every hour", 24: "every day", 168: "every week" };

/** When it sleeps by itself, and when that is next. */
export function scheduleText({ interval_hours, last_consolidated_at }: ConsolidationConfig, now = Date.now()): string {
  if (!interval_hours) return "It does not sleep by itself.";
  const often = `It sleeps ${EVERY[interval_hours] ?? `every ${formatCount(interval_hours)} hours`}`;
  const last = last_consolidated_at ? Date.parse(last_consolidated_at) : NaN;
  const next = last + interval_hours * 3_600_000;
  if (Number.isNaN(last) || next <= now) return `${often}, next in a few minutes.`;
  return `${often}, next ${new Date(next).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}.`;
}
