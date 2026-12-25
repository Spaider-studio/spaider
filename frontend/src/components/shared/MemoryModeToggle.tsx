"use client";

/**
 * MemoryModeToggle — a self-contained per-agent memory switch.
 *
 * Fetches and sets one specific agent's memory_mode (off | on) via
 * /api/v1/agents/{id}/memory-mode. Unlike the graph-scoped MemoryModeContext,
 * this is bound to the agentId prop, so it is safe to render one per agent
 * card. Owns its own fetch + POST lifecycle; no required wiring.
 */

import { useEffect, useState } from "react";
import { Brain, Loader2 } from "lucide-react";
import { getMemoryMode, setMemoryMode as apiSetMemoryMode } from "@/lib/api";

export default function MemoryModeToggle({
  agentId,
  initial,
}: {
  agentId: string;
  initial?: "off" | "on" | null;
}) {
  // null = still loading the current value
  const [mode, setMode] = useState<"off" | "on" | null>(initial ?? null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    // The list response already gave us the value.
    if (initial !== undefined && initial !== null) return;
    let cancelled = false;
    getMemoryMode(agentId)
      .then((m) => {
        if (!cancelled) setMode(m);
      })
      .catch(() => {
        if (!cancelled) setMode("on"); // default assumption on read failure
      });
    return () => {
      cancelled = true;
    };
  }, [agentId, initial]);

  async function toggle(next: "off" | "on") {
    if (busy || next === mode) return;
    setBusy(true);
    try {
      const confirmed = await apiSetMemoryMode(agentId, next);
      setMode(confirmed);
    } catch {
      // leave the switch where it was on failure
    } finally {
      setBusy(false);
    }
  }

  const isOn = mode === "on";
  const ready = mode !== null;

  return (
    <div
      className="flex items-center gap-2"
      title="On: what helped comes up first, and what nobody uses fades. Off: only the fit to the question counts."
    >
      <Brain
        className={`w-3.5 h-3.5 flex-shrink-0 transition-colors ${
          isOn ? "text-main" : "text-quiet"
        }`}
      />
      <span className="text-[11px] text-quiet">Learn from use</span>

      <div
        className={`flex items-center gap-0.5 rounded-lg border p-0.5 transition-all duration-300 ${
          isOn
            ? "border-main/50 bg-main/10"
            : "border-line bg-raised"
        }`}
      >
        <button
          onClick={() => toggle("off")}
          aria-pressed={ready && !isOn}
          disabled={busy || !ready}
          className={`px-2 py-0.5 rounded-md text-[11px] font-medium transition-all duration-200 ${
            ready && !isOn
              ? "bg-line text-ink"
              : "text-quiet hover:text-quiet"
          }`}
        >
          Off
        </button>
        <button
          onClick={() => toggle("on")}
          aria-pressed={ready && isOn}
          disabled={busy || !ready}
          className={`flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium transition-all duration-200 ${
            isOn
              ? "bg-main text-on"
              : "text-quiet hover:text-quiet"
          }`}
        >
          {busy ? <Loader2 className="w-3 h-3 animate-spin" /> : null}
          On
        </button>
      </div>
    </div>
  );
}
