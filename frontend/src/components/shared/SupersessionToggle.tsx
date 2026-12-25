"use client";

/**
 * SupersessionToggle — per-agent contradiction/update resolution.
 *
 * On = working memory: a fact that updates a functional attribute (new CEO,
 * moved HQ) supersedes the prior one, so retrieval returns the current value.
 * Off = archive memory: keep the full history; nothing is superseded.
 * Bound to the agentId prop; owns its own fetch/set lifecycle.
 */

import { useEffect, useState } from "react";
import { History, Loader2, Zap } from "lucide-react";
import { getSupersession, setSupersession as apiSetSupersession } from "@/lib/api";

export default function SupersessionToggle({
  agentId,
  initial,
}: {
  agentId: string;
  initial?: boolean | null;
}) {
  const [on, setOn] = useState<boolean | null>(initial ?? null); // null = loading
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    // The list response already gave us the value.
    if (initial !== undefined && initial !== null) return;
    let cancelled = false;
    getSupersession(agentId)
      .then((v) => {
        if (!cancelled) setOn(v);
      })
      .catch(() => {
        if (!cancelled) setOn(false);
      });
    return () => {
      cancelled = true;
    };
  }, [agentId, initial]);

  async function toggle(next: boolean) {
    if (busy || next === on) return;
    setBusy(true);
    try {
      const confirmed = await apiSetSupersession(agentId, next);
      setOn(confirmed);
    } catch {
      // leave the switch where it was on failure
    } finally {
      setBusy(false);
    }
  }

  const ready = on !== null;

  return (
    <div
      className="flex items-center gap-2"
      title="Replace: a newer fact takes the place of the old one, and answers use only the new one. Keep both: the full history stays."
    >
      {on ? (
        <Zap className="w-3.5 h-3.5 flex-shrink-0 text-warn" />
      ) : (
        <History className="w-3.5 h-3.5 flex-shrink-0 text-quiet" />
      )}
      <span className="text-[11px] text-quiet">When a fact changes</span>

      <div
        className={`flex items-center gap-0.5 rounded-lg border p-0.5 transition-all duration-300 ${
          on
            ? "border-warn/50 bg-warn/10"
            : "border-line bg-raised"
        }`}
      >
        <button
          onClick={() => toggle(false)}
          aria-pressed={ready && !on}
          disabled={busy || !ready}
          className={`px-2 py-0.5 rounded-md text-[11px] font-medium transition-all duration-200 ${
            ready && !on
              ? "bg-line text-ink"
              : "text-quiet hover:text-quiet"
          }`}
        >
          Keep both
        </button>
        <button
          onClick={() => toggle(true)}
          aria-pressed={ready && !!on}
          disabled={busy || !ready}
          className={`flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium transition-all duration-200 ${
            on
              ? "bg-warn text-on"
              : "text-quiet hover:text-quiet"
          }`}
        >
          {busy ? <Loader2 className="w-3 h-3 animate-spin" /> : null}
          Replace
        </button>
      </div>
    </div>
  );
}
