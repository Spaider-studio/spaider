"use client";

import { useCallback, useEffect, useState } from "react";
import { Button, Empty, ErrorNote, reason } from "@/components/shared/ui";
import { answerStillTrue, listOldFacts, setAskAfter, undoReview, type StillTrue as Found } from "@/lib/api";
import { formatAge, formatDate } from "@/lib/utils";

const SPANS = [
  { days: 90, label: "3 months" },
  { days: 180, label: "6 months" },
  { days: 365, label: "a year" },
  { days: 0, label: "Never ask" },
];

/** Facts nobody touched for a long time. A person keeps or retires each, and can take it back. */
export default function StillTrue({ agentId }: { agentId: string }) {
  const [found, setFound] = useState<Found | null>(null);
  const [answered, setAnswered] = useState<Record<string, { decision: string; kept: boolean }>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(() => {
    listOldFacts(agentId)
      .then((next) => {
        setFound(next);
        setAnswered({});
      })
      .catch((e) => setError(reason(e)));
  }, [agentId]);
  useEffect(load, [load]);

  async function act(id: string, action: () => Promise<void>) {
    setBusy(id);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(reason(e));
    }
    setBusy("");
  }

  const decide = (id: string, kept: boolean) =>
    act(id, async () => {
      const decision = await answerStillTrue(agentId, id, kept);
      setAnswered((before) => ({ ...before, [id]: { decision: decision.id, kept } }));
    });
  const undo = (id: string) =>
    act(id, async () => {
      await undoReview(answered[id].decision);
      setAnswered((before) => Object.fromEntries(Object.entries(before).filter(([key]) => key !== id)));
    });

  const spans = found && !SPANS.some((span) => span.days === found.after_days)
    ? [{ days: found.after_days, label: `${found.after_days} days` }, ...SPANS]
    : SPANS;
  return (
    <>
      <p className="mb-3 text-sm text-zinc-400">
        A fact can go out of date without anyone saying so. These were not written, confirmed or used for a long time.
        Nothing happens to them by itself.
      </p>
      {found && (
        <label className="mb-4 flex flex-wrap items-center gap-2 text-xs text-zinc-400">
          Ask after
          <select
            value={found.after_days}
            disabled={!found.may_change}
            title={found.may_change ? undefined : "Only stewards of this knowledge base can change this."}
            onChange={(event) => void act("span", async () => {
              await setAskAfter(agentId, Number(event.target.value));
              load();
            })}
            className="rounded border border-white/10 bg-black/30 px-2 py-1 text-sm"
          >
            {spans.map((span) => (
              <option key={span.days} value={span.days}>
                {span.label}
              </option>
            ))}
          </select>
        </label>
      )}
      <ErrorNote message={error} />
      {!found && !error && <Empty>Loading…</Empty>}
      {found?.after_days === 0 && <Empty>This knowledge base does not ask.</Empty>}
      {found && found.after_days > 0 && found.total === 0 && <Empty>Everything here was written, confirmed or used since.</Empty>}
      <ul className="space-y-3">
        {found?.facts.map((fact) => {
          const answer = answered[fact.id];
          return (
            <li key={fact.id} className="rounded-lg border border-white/10 bg-white/[0.02] px-4 py-3">
              <p className={`text-sm [overflow-wrap:anywhere] ${answer && !answer.kept ? "text-zinc-400 line-through" : "text-zinc-100"}`}>
                {fact.text}
              </p>
              <p className="mt-1 text-xs text-zinc-400 [overflow-wrap:anywhere]">
                written by {fact.written_by ?? "someone unknown"}
                {fact.written_at && <span title={formatDate(fact.written_at)}>, {formatAge(fact.written_at)}</span>}
                {fact.last_used_at ? `, last used ${formatAge(fact.last_used_at)}` : ", never used in an answer"}
              </p>
              {found.may_decide && (
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  {answer ? (
                    <>
                      <span role="status" className="text-xs text-zinc-300">
                        {answer.kept ? "Still true, asked again later" : "Retired, no longer handed out"}
                      </span>
                      <Button disabled={busy === fact.id} onClick={() => void undo(fact.id)}>
                        Undo
                      </Button>
                    </>
                  ) : (
                    <>
                      <Button disabled={busy === fact.id} onClick={() => void decide(fact.id, true)}>
                        Still true
                      </Button>
                      <Button disabled={busy === fact.id} onClick={() => void decide(fact.id, false)}>
                        No longer true
                      </Button>
                    </>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {found && found.total > found.facts.length && (
        <p className="mt-4 text-sm text-zinc-400">
          {found.facts.length} of {found.total}.{" "}
          <Button onClick={load} disabled={!Object.keys(answered).length}>
            Show the next ones
          </Button>
        </p>
      )}
    </>
  );
}
