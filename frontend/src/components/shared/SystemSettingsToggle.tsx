"use client";

import { useEffect, useState } from "react";
import { Brain, Loader2, AlertCircle } from "lucide-react";
import { getSystemSettings, setReflectionEnabled } from "@/lib/api";

// ---------------------------------------------------------------------------
// SystemSettingsToggle
// ---------------------------------------------------------------------------
// Isolated component — fetches its own state, owns the POST lifecycle.
// Drop it anywhere in the UI with no required props.
// ---------------------------------------------------------------------------

export default function SystemSettingsToggle() {
  // null = loading, undefined = fetch failed
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [toggling, setToggling] = useState(false);
  const [fetchError, setFetchError] = useState(false);
  const [saveError, setSaveError] = useState("");

  // Load initial state on mount
  useEffect(() => {
    getSystemSettings()
      .then((s) => setEnabled(s.auto_reflection))
      .catch(() => setFetchError(true));
  }, []);

  async function handleToggle() {
    if (enabled === null || toggling) return;
    const next = !enabled;
    setToggling(true);
    setSaveError("");
    try {
      const confirmed = await setReflectionEnabled(next);
      // Only update UI on confirmed server response (pessimistic update)
      setEnabled(confirmed.auto_reflection);
    } catch (e) {
      // The switch stays where it was, so say why.
      setSaveError(e instanceof Error ? e.message : "It could not be saved.");
    } finally {
      setToggling(false);
    }
  }

  // ── Loading skeleton ───────────────────────────────────────────────────────
  if (enabled === null && !fetchError) {
    return (
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-lg bg-raised border border-line flex items-center justify-center">
            <Brain className="w-4 h-4 text-quiet" />
          </div>
          <div className="flex flex-col gap-1">
            <div className="h-3 w-40 bg-line rounded animate-pulse" />
            <div className="h-2.5 w-56 bg-raised rounded animate-pulse" />
          </div>
        </div>
        <div className="w-11 h-6 bg-line rounded-full animate-pulse" />
      </div>
    );
  }

  // ── Fetch error ────────────────────────────────────────────────────────────
  if (fetchError) {
    return (
      <div className="flex items-center gap-2 text-xs text-no">
        <AlertCircle className="w-3.5 h-3.5 flex-shrink-0" />
        Could not reach backend — check your connection.
      </div>
    );
  }

  // ── Main render ───────────────────────────────────────────────────────────
  return (
    <div className="flex items-center justify-between gap-4">
      {/* Left: icon + label + status badge */}
      <div className="flex items-center gap-3 min-w-0">
        <div
          className={[
            "w-8 h-8 rounded-lg border flex items-center justify-center flex-shrink-0 transition-all duration-300",
            enabled
              ? "bg-yes/10 border-yes/30"
              : "bg-raised border-line",
          ].join(" ")}
        >
          <Brain
            className={[
              "w-4 h-4 transition-colors duration-300",
              enabled ? "text-yes" : "text-quiet",
            ].join(" ")}
          />
        </div>

        <div className="flex flex-col gap-0.5 min-w-0">
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium text-ink">
              Tidy up by itself
            </span>

            {/* Pulsing active badge */}
            {enabled && (
              <span className="flex items-center gap-1 text-[10px] text-yes animate-pulse">
                <span className="w-1.5 h-1.5 rounded-full bg-yes inline-block" />
                On
              </span>
            )}
          </div>
          <p className="text-[11px] text-quiet leading-tight">
            {enabled
              ? "Joins duplicates, removes loose ends, and lets fade what nobody uses, on the schedule of each knowledge base."
              : "Off. You can still tidy up each knowledge base by hand."}
          </p>
          {saveError && (
            <p role="alert" className="text-[11px] text-no">
              Not changed: {saveError}
            </p>
          )}
        </div>
      </div>

      {/* Right: animated pill toggle */}
      <button
        role="switch"
        aria-label="Tidy up by itself"
        aria-checked={enabled ?? false}
        onClick={handleToggle}
        disabled={toggling}
        className={[
          "relative flex-shrink-0 w-11 h-6 rounded-full transition-all duration-300 focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-card",
          enabled
            ? "bg-yes focus-visible:ring-yes"
            : "bg-edge focus-visible:ring-quiet",
          toggling ? "opacity-60 cursor-not-allowed" : "cursor-pointer",
        ].join(" ")}
        title={enabled ? "Switch off" : "Switch on"}
      >
        {/* Thumb */}
        <span
          className={[
            "absolute top-0.5 left-0.5 w-5 h-5 rounded-full flex items-center justify-center",
            "bg-on shadow-sm transition-transform duration-300",
            enabled ? "translate-x-5" : "translate-x-0",
          ].join(" ")}
        >
          {toggling && (
            <Loader2 className="w-3 h-3 text-quiet animate-spin" />
          )}
        </span>
      </button>
    </div>
  );
}
