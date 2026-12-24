"use client";

import { useEffect, useState } from "react";
import KbPage from "@/components/shared/KbPage";
import { Controls } from "@/components/shared/NeedsRight";
import { Empty, ErrorNote, reason } from "@/components/shared/ui";
import { useKbMay } from "@/hooks/useAccess";
import { getUsage, type Usage } from "@/lib/api";

const RANGES = [7, 30, 90];
// The API counts by UTC day, so a day must not move when it is written out.
const dayLabel = (day: string) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString(undefined, { day: "numeric", month: "short", timeZone: "UTC" });

/** One count per day. The heading reads out the day under the pointer. */
function PerDay({ title, unit, color, days }: { title: string; unit: string; color: string; days: { day: string; n: number }[] }) {
  const [at, setAt] = useState<number | null>(null);
  const most = Math.max(...days.map((item) => item.n));
  const total = days.reduce((sum, item) => sum + item.n, 0);
  const shown = at === null ? null : days[at];
  return (
    <figure className="rounded border border-white/10 p-4">
      <figcaption className="mb-3">
        <span className="block text-sm text-zinc-300">{title}</span>
        <span className="text-2xl font-semibold">{(shown?.n ?? total).toLocaleString()}</span>{" "}
        <span className="text-xs text-zinc-400">{shown ? `on ${dayLabel(shown.day)}` : unit}</span>
      </figcaption>
      <div
        role="img"
        aria-label={`${title}: ${total} in ${days.length} days, at most ${most} on one day`}
        className="flex h-28 items-end gap-0.5 border-b border-white/20"
        onPointerLeave={() => setAt(null)}
      >
        {days.map((item, index) => (
          <div
            key={item.day}
            className="flex h-full flex-1 items-end justify-center"
            onPointerEnter={() => setAt(index)}
            onPointerDown={() => setAt(index)}
          >
            <div
              className="w-full max-w-6 rounded-t"
              style={{
                height: item.n ? `max(2px, ${(100 * item.n) / most}%)` : 0,
                background: color,
                opacity: at === null || at === index ? 1 : 0.45,
              }}
            />
          </div>
        ))}
      </div>
      <div className="mt-1 flex justify-between text-xs text-zinc-400">
        <span>{dayLabel(days[0].day)}</span>
        <span>{dayLabel(days[days.length - 1].day)}</span>
      </div>
    </figure>
  );
}

function UsageOf({ agentId }: { agentId: string }) {
  const maySee = useKbMay("kb.audit", agentId);
  const [days, setDays] = useState(30);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!maySee) return;
    let current = true;
    getUsage(agentId, days)
      .then((found) => current && (setUsage(found), setError("")))
      .catch((e) => current && setError(reason(e)));
    return () => {
      current = false;
    };
  }, [agentId, days, maySee]);

  if (maySee === false) {
    return (
      <Controls allowed={false} right="kb.audit" note="Only stewards and auditors of this knowledge base can see how it is used.">
        {null}
      </Controls>
    );
  }
  const used = usage?.people.length;
  return (
    <>
      <p className="mb-4 max-w-2xl text-sm text-zinc-400">
        How often agents and people wrote to this knowledge base and asked it, counted from the audit log. No text is kept
        for this.
      </p>
      <label className="mb-4 flex items-center gap-2 text-xs text-zinc-400">
        Time
        <select
          value={days}
          onChange={(event) => setDays(Number(event.target.value))}
          className="rounded border border-white/10 bg-black/30 px-2 py-1 text-sm"
        >
          {RANGES.map((range) => (
            <option key={range} value={range}>
              Last {range} days
            </option>
          ))}
        </select>
      </label>
      <ErrorNote message={error} />
      {usage && !usage.complete && (
        <p role="status" className="mb-3 max-w-2xl rounded border border-amber-500/40 bg-amber-500/10 p-2 text-sm">
          A part of the audit log did not answer, so these numbers are too low.
        </p>
      )}
      {usage && !used && <Empty>Nobody has used this knowledge base in the last {days} days.</Empty>}
      {usage && !!used && (
        <>
          <div className="mb-6 grid gap-4 lg:grid-cols-2">
            <PerDay title="Written" unit="texts and notes" color="#3987e5" days={usage.days.map((item) => ({ day: item.day, n: item.written }))} />
            <PerDay title="Asked" unit="questions and searches" color="#199e70" days={usage.days.map((item) => ({ day: item.day, n: item.asked }))} />
          </div>
          <h2 className="mb-1 text-sm font-medium">By whom</h2>
          <div className="overflow-x-auto">
            <table className="w-full max-w-2xl text-left text-sm">
              <thead className="text-xs text-zinc-400">
                <tr className="border-b border-white/10">
                  <th className="py-1 pr-4 font-normal">Person or agent</th>
                  <th className="py-1 pr-4 text-right font-normal">Written</th>
                  <th className="py-1 pr-4 text-right font-normal">Asked</th>
                  <th className="py-1 font-normal">Last</th>
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {usage.people.map((person) => (
                  <tr key={person.id ?? "unknown"} className="border-b border-white/5">
                    <td className="py-1.5 pr-4">{person.name ?? (person.id ? "Someone who was removed" : "Not recorded")}</td>
                    <td className="py-1.5 pr-4 text-right">{person.written}</td>
                    <td className="py-1.5 pr-4 text-right">{person.asked}</td>
                    <td className="py-1.5 whitespace-nowrap">{dayLabel(person.last_day)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <details className="mt-4 text-sm">
            <summary className="cursor-pointer text-zinc-400">Every day as a table</summary>
            <table className="mt-2 text-left tabular-nums">
              <thead className="text-xs text-zinc-400">
                <tr>
                  <th className="pr-6 font-normal">Day</th>
                  <th className="pr-6 text-right font-normal">Written</th>
                  <th className="text-right font-normal">Asked</th>
                </tr>
              </thead>
              <tbody>
                {usage.days.map((item) => (
                  <tr key={item.day}>
                    <td className="pr-6">{dayLabel(item.day)}</td>
                    <td className="pr-6 text-right">{item.written}</td>
                    <td className="text-right">{item.asked}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        </>
      )}
    </>
  );
}

export default function UsagePage() {
  return <KbPage title="Usage">{(agentId) => <UsageOf key={agentId} agentId={agentId} />}</KbPage>;
}
