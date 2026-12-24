"use client";

import { useState } from "react";
import SupersessionToggle from "@/components/shared/SupersessionToggle";
import { ErrorNote, reason } from "@/components/shared/ui";
import { setReviewMode, type ReviewMode } from "@/lib/api";

export const MODES: { id: ReviewMode; label: string; who: string }[] = [
  { id: "off", label: "Off", who: "New statements count at once." },
  {
    id: "contributors",
    label: "Contributors",
    who: "Statements of those without edit rights wait. Agents connected with spaider mcp install are among them.",
  },
  { id: "everyone", label: "Everyone", who: "Every new statement waits, also those of editors and stewards." },
];

/** Whose statements wait. Only stewards change that, everyone else reads it. */
export default function ReviewSettings({
  agentId,
  mode,
  mayChange,
  mayEdit,
  onChanged,
}: {
  agentId: string;
  mode: ReviewMode;
  mayChange: boolean;
  mayEdit: boolean;
  onChanged: (mode: ReviewMode) => void;
}) {
  // The choice on its way to the server, shown right away.
  const [chosen, setChosen] = useState<ReviewMode | null>(null);
  const [error, setError] = useState("");

  async function change(next: ReviewMode) {
    setChosen(next);
    setError("");
    try {
      onChanged((await setReviewMode(agentId, next)).mode);
    } catch (e) {
      setError(reason(e));
    } finally {
      setChosen(null);
    }
  }

  const current = MODES.find((item) => item.id === mode);

  return (
    <details className="mb-5 rounded border border-white/10 p-3 text-sm">
      <summary className="cursor-pointer font-medium">
        Who has to wait: {current?.label ?? mode}
      </summary>
      <ErrorNote message={error} />
      {mayChange ? (
        <fieldset disabled={chosen !== null} className="mt-3 space-y-2">
          <legend className="sr-only">Whose new statements wait for approval</legend>
          {MODES.map((item) => (
            <label key={item.id} className="flex items-start gap-2">
              <input
                type="radio"
                name="review-mode"
                className="mt-1"
                checked={(chosen ?? mode) === item.id}
                onChange={() => void change(item.id)}
              />
              <span>
                {item.label} <span className="block text-xs text-zinc-400">{item.who}</span>
              </span>
            </label>
          ))}
        </fieldset>
      ) : (
        <p className="mt-2 text-xs text-zinc-400">{current?.who} Only stewards can change this.</p>
      )}
      {mayEdit && (
        <div className="mt-4 border-t border-white/10 pt-3">
          {/* It follows the choice above until somebody sets it, so read it again. */}
          <SupersessionToggle key={mode} agentId={agentId} />
          <p className="mt-2 text-xs text-zinc-400">
            With Working, a new fact can replace an older one it contradicts. What is certain happens without asking and
            can be undone here, everything else waits as a dispute.
          </p>
        </div>
      )}
    </details>
  );
}
