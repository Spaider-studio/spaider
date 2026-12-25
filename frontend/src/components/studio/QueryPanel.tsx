"use client";

import { authFetch } from "@/lib/auth";
import { useState, useRef } from "react";
import { Search, AlertCircle, X, Zap, ThumbsUp, ThumbsDown, Brain } from "lucide-react";
import { useGraph } from "@/hooks/useGraph";
import { useMemoryMode } from "@/context/MemoryModeContext";
import { queryNL } from "@/lib/api";
import { eventReader } from "@/lib/sse";
import type { Citation, GraphNode, GraphEdge } from "@/lib/types";
import { formatDate } from "@/lib/utils";

const BASE_URL = "/api/v1";

function avgStrength(nodeId: string, edges: GraphEdge[]): number {
  const weights = edges
    .filter((e) => e.source === nodeId || e.target === nodeId)
    .map((e) => e.utility_weight ?? 1.0);
  if (weights.length === 0) return 1.0;
  return weights.reduce((a, b) => a + b, 0) / weights.length;
}

function StrengthBar({ value }: { value: number }) {
  const pct = Math.min(100, ((value - 0.1) / (2.0 - 0.1)) * 100);
  const color =
    value >= 1.5 ? "var(--yes)" : value >= 1.0 ? "var(--main)" : "var(--quiet)";
  return (
    <div className="flex items-center gap-1.5 flex-1 min-w-0">
      <div className="flex-1 h-1 bg-raised rounded-full overflow-hidden">
        <div
          className="h-full rounded-full transition-all duration-700"
          style={{ width: `${pct}%`, backgroundColor: color }}
        />
      </div>
      <span className="text-[10px] font-mono shrink-0" style={{ color }}>
        {value.toFixed(2)}
      </span>
    </div>
  );
}

interface V2Result {
  nodes: GraphNode[];
  edges: GraphEdge[];
  nodeIds: string[];
}

const TOP_K_STEPS = [
  { value: 8,  label: "Small",  hint: "< 1k nodes" },
  { value: 20, label: "Medium", hint: "1k – 50k"   },
  { value: 50, label: "Large",  hint: "50k+ nodes"  },
] as const;

/** When it was written, by whom, and whether a person approved it. */
function origin({ written_at, written_by, approved_at, approved_by }: Citation): string {
  const parts = [];
  if (written_at) parts.push(`written ${formatDate(written_at)}${written_by ? ` by ${written_by}` : ""}`);
  if (approved_at) parts.push(`approved by ${approved_by ?? "a person"}`);
  return parts.join(", ");
}

export default function QueryPanel() {
  const [question, setQuestion] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [answer, setAnswer] = useState("");
  const [fromCache, setFromCache] = useState(false);
  const [v2Result, setV2Result] = useState<V2Result | null>(null);
  const [feedback, setFeedback] = useState<"up" | "down" | null>(null);
  const [feedbackSent, setFeedbackSent] = useState(false);
  const [topKIndex, setTopKIndex] = useState(0);
  const abortRef = useRef<AbortController | null>(null);
  const [queryId, setQueryId] = useState<string | null>(null);
  const [citations, setCitations] = useState<Citation[]>([]);
  const { agentId, clearHighlights, highlightedIds } = useGraph();
  const { memoryMode } = useMemoryMode();
  const isV2 = memoryMode === "on";

  async function handleQuery() {
    if (!question.trim() || loading) return;

    setLoading(true);
    setError(null);
    setAnswer("");
    setFromCache(false);
    setV2Result(null);
    setQueryId(null);
    setCitations([]);
    setFeedback(null);
    setFeedbackSent(false);

    const topK = TOP_K_STEPS[topKIndex].value;

    if (isV2) {
      // V2: full endpoint so we get subgraph + utility_weight for strength display
      try {
        const res = await queryNL(question, agentId ?? "", topK);
        setAnswer(res.answer);
        setQueryId(res.query_id ?? null);
        setCitations(res.citations ?? []);
        setV2Result({
          nodes: res.subgraph.nodes,
          edges: res.subgraph.edges,
          nodeIds: res.subgraph.nodes.map((n) => n.id),
        });
      } catch (e: unknown) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setLoading(false);
      }
      return;
    }

    // V1: streaming
    abortRef.current = new AbortController();
    try {
      const res = await authFetch(`${BASE_URL}/query/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, agent_id: agentId, top_k: topK }),
        signal: abortRef.current.signal,
      });

      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail ?? `HTTP ${res.status}`);
      }

      const reader = res.body?.getReader();
      if (!reader) throw new Error("No response body");
      const decoder = new TextDecoder();
      const read = eventReader();

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        for (const { event, data: token } of read(decoder.decode(value, { stream: true }))) {
          if (event === "meta") {
            const meta = JSON.parse(token || "{}");
            setQueryId(meta.query_id ?? null);
            setCitations(meta.citations ?? []);
            continue;
          }
          if (token === "[DONE]") break;
          if (token.startsWith("[ERROR]")) { setError(token.slice(8)); break; }
          setAnswer((prev) => prev + token);
        }
      }
    } catch (e: unknown) {
      if (e instanceof Error && e.name !== "AbortError") setError(e.message);
    } finally {
      setLoading(false);
      abortRef.current = null;
    }
  }

  async function submitFeedback(success: boolean) {
    if (feedbackSent || (!queryId && (!v2Result || v2Result.nodeIds.length === 0))) return;
    setFeedback(success ? "up" : "down");
    try {
      await authFetch(`${BASE_URL}/system/feedback`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query_id: queryId ?? crypto.randomUUID(),
          used_node_ids: queryId ? [] : v2Result?.nodeIds ?? [],
          agent_id: agentId,
          success,
        }),
      });
      setFeedbackSent(true);
    } catch {
      // best-effort
    }
  }

  function handleStop() {
    abortRef.current?.abort();
    setLoading(false);
  }

  function handleKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); handleQuery(); }
  }

  const topNodes = v2Result
    ? [...v2Result.nodes]
        .map((n) => ({ ...n, strength: avgStrength(n.id, v2Result.edges) }))
        .sort((a, b) => b.strength - a.strength)
        .slice(0, 6)
    : [];

  return (
    <div className="flex flex-col gap-3">
      <h3 className="text-xs font-semibold text-quiet">
        Ask
      </h3>

      {/* Adaptive-memory banner (agent memory_mode = on) */}
      {isV2 && (
        <div className="flex items-start gap-2 px-2.5 py-1.5 rounded-lg bg-main/10 border border-main/15">
          <Brain className="w-3.5 h-3.5 text-main shrink-0 mt-0.5" />
          <div className="flex flex-col min-w-0 leading-tight">
            <span className="text-xs text-main font-medium">
              Learns from use
            </span>
            <span className="text-[10px] text-main">
              What helps comes first, what nobody uses fades
            </span>
          </div>
        </div>
      )}

      <div className="flex gap-2">
        <input
          className="flex-1 min-w-0 bg-card border border-line rounded-lg px-3 py-2 text-sm text-ink placeholder-quiet focus:outline-none focus:border-main transition-colors"
          placeholder="What do you want to know?"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={loading}
        />
        {loading ? (
          <button
            onClick={handleStop}
            aria-label="Stop the question"
            className="flex items-center justify-center bg-no/10 hover:bg-no/15 border border-no/30 text-no rounded-lg px-3 py-2 transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        ) : (
          <button
            onClick={handleQuery}
            disabled={!question.trim()}
            aria-label="Ask"
            className="flex items-center justify-center bg-raised hover:bg-line border border-line disabled:opacity-40 text-quiet rounded-lg px-3 py-2 transition-colors"
          >
            <Search className="w-4 h-4" />
          </button>
        )}
      </div>

      {/* Retrieval depth slider */}
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between">
          <span className="text-[10px] text-quiet">How much to read</span>
          <span className="text-[10px] text-quiet font-mono">
            {TOP_K_STEPS[topKIndex].label}
            <span className="text-quiet ml-1">· {TOP_K_STEPS[topKIndex].value} sources</span>
          </span>
        </div>
        <input
          type="range"
          aria-label="How much to read"
          aria-valuetext={TOP_K_STEPS[topKIndex].label}
          min={0}
          max={TOP_K_STEPS.length - 1}
          step={1}
          value={topKIndex}
          onChange={(e) => setTopKIndex(Number(e.target.value))}
          disabled={loading}
          className="w-full h-1 rounded-full appearance-none cursor-pointer disabled:opacity-40
            bg-line accent-main"
        />
        <div className="flex justify-between">
          {TOP_K_STEPS.map((step, i) => (
            <button
              key={step.value}
              onClick={() => setTopKIndex(i)}
              disabled={loading}
              className={`text-[9px] transition-colors disabled:opacity-40 ${
                topKIndex === i ? "text-main" : "text-quiet hover:text-quiet"
              }`}
            >
              {step.label}
              <span className="block text-[8px] text-quiet">{step.hint}</span>
            </button>
          ))}
        </div>
      </div>

      {highlightedIds.size > 0 && (
        <div className="flex items-center gap-2 text-xs text-quiet">
          <div className="w-1.5 h-1.5 rounded-full bg-warn animate-pulse" />
          <span>{highlightedIds.size} things highlighted</span>
          <button
            onClick={clearHighlights}
            className="ml-auto flex items-center gap-1 text-quiet hover:text-quiet transition-colors"
          >
            <X className="w-3 h-3" /> Clear
          </button>
        </div>
      )}

      {error && (
        <div className="flex items-start gap-2 bg-no/10 border border-no/15 rounded-lg p-3 text-xs text-no">
          <AlertCircle className="w-3.5 h-3.5 mt-0.5 shrink-0" />
          {error}
        </div>
      )}

      {(answer || loading) && (
        <div className="flex flex-col gap-2">
          {fromCache && (
            <div className="flex items-center gap-1 text-xs text-warn">
              <Zap className="w-3 h-3" /> Answered from an earlier question
            </div>
          )}

          {/* Answer box */}
          <div className="bg-card border border-line rounded-lg p-3 text-sm text-ink leading-relaxed min-h-[2.5rem] whitespace-pre-wrap [overflow-wrap:anywhere]">
            {answer}
            {loading && (
              <span className="inline-block w-1.5 h-4 bg-main ml-0.5 animate-pulse align-middle" />
            )}
          </div>

          {!loading && citations.length > 0 && (
            <ul aria-label="What this rests on" className="grid gap-1 text-xs text-quiet">
              {citations.map((citation) => (
                <li key={citation.ref} className="rounded bg-ink/5 px-2 py-1 [overflow-wrap:anywhere]">
                  [{citation.ref}] {citation.label.replace(/^fact: /, "")}
                  <span className="block text-quiet">{origin(citation)}</span>
                </li>
              ))}
            </ul>
          )}

          {!isV2 && !loading && queryId && (
            <div className="flex items-center gap-2 text-[10px] text-quiet">
              {feedbackSent ? (
                <span>Thanks, feedback saved.</span>
              ) : (
                <>
                  <span>Was this right?</span>
                  <button onClick={() => submitFeedback(true)} className="rounded bg-ink/5 px-2 py-0.5">
                    Yes
                  </button>
                  <button onClick={() => submitFeedback(false)} className="rounded bg-ink/5 px-2 py-0.5">
                    No
                  </button>
                </>
              )}
            </div>
          )}

          {/* ── How much each fact counts ── */}
          {isV2 && !loading && topNodes.length > 0 && (
            <div className="flex flex-col gap-2 rounded-lg border border-main/15 bg-card p-3">

              {/* Header */}
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5">
                  <div className="w-1.5 h-1.5 rounded-full bg-main animate-pulse" />
                  <span className="text-[10px] font-semibold text-main">
                    How much each fact counts
                  </span>
                </div>
                <span className="text-[10px] text-main">
                  {v2Result?.nodes.length} things
                </span>
              </div>

              {/* Node strength bars */}
              <div className="flex flex-col gap-1.5">
                {topNodes.map((n) => (
                  <div key={n.id} className="flex items-center gap-2 min-w-0">
                    <span className="text-[10px] text-quiet truncate w-24 shrink-0">
                      {n.label}
                    </span>
                    <StrengthBar value={n.strength} />
                    {n.strength >= 1.5 && (
                      <span className="text-[9px] text-main shrink-0">★</span>
                    )}
                  </div>
                ))}
              </div>

              {/* Legend */}
              <div className="flex items-center gap-3 text-[9px] text-main pt-0.5">
                <span className="flex items-center gap-1">
                  <span className="inline-block w-2 h-0.5 bg-quiet rounded" />
                  weak
                </span>
                <span className="flex items-center gap-1">
                  <span className="inline-block w-2 h-0.5 bg-main rounded" />
                  normal
                </span>
                <span className="flex items-center gap-1">
                  <span className="inline-block w-2 h-0.5 bg-main rounded" />
                  strong ★
                </span>
              </div>

              {/* Hebbian feedback */}
              <div className="flex items-center gap-2 pt-1.5 border-t border-main/15">
                <span className="text-[10px] text-main">Was this right?</span>
                {feedbackSent ? (
                  <span
                    className={`text-[10px] font-medium ${
                      feedback === "up" ? "text-yes" : "text-no"
                    }`}
                  >
                    {feedback === "up"
                      ? "Saved. It comes up more easily now."
                      : "Saved. It comes up less easily now."}
                  </span>
                ) : (
                  <div className="flex gap-1.5 ml-auto">
                    <button
                      onClick={() => submitFeedback(true)}
                      className="flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-yes/10 hover:bg-yes/15 border border-yes/15 text-yes transition-colors"
                    >
                      <ThumbsUp className="w-2.5 h-2.5" /> Yes
                    </button>
                    <button
                      onClick={() => submitFeedback(false)}
                      className="flex items-center gap-1 text-[10px] px-2 py-0.5 rounded bg-no/10 hover:bg-no/15 border border-no/15 text-no transition-colors"
                    >
                      <ThumbsDown className="w-2.5 h-2.5" /> No
                    </button>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
