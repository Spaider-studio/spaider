"use client";

import { useCallback, useEffect, useState } from "react";
import KbPage from "@/components/shared/KbPage";
import { Controls } from "@/components/shared/NeedsRight";
import { Button, Empty, ErrorNote, reason } from "@/components/shared/ui";
import { useKbMay } from "@/hooks/useAccess";
import {
  getConsolidationConfig,
  getSleepReport,
  runSleep,
  type ConsolidationConfig,
  type SleepReport,
} from "@/lib/api";
import { PASSES, resultOf, scheduleText } from "@/lib/sleep";

function Learning({ agentId }: { agentId: string }) {
  // undefined until the answer is there, null if it has never slept.
  const [report, setReport] = useState<SleepReport | null | undefined>(undefined);
  const [schedule, setSchedule] = useState<ConsolidationConfig | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const steward = useKbMay("kb.manage", agentId);

  const load = useCallback(() => {
    setError("");
    getSleepReport(agentId)
      .then(setReport)
      .catch((e) => setError(`The last report could not be loaded: ${reason(e)}`));
    getConsolidationConfig(agentId)
      .then(setSchedule)
      .catch(() => setSchedule(null));
  }, [agentId]);

  useEffect(load, [load]);

  async function run() {
    setBusy(true);
    setError("");
    try {
      setReport(await runSleep(agentId));
      setSchedule(await getConsolidationConfig(agentId));
    } catch (e) {
      setError(reason(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <p className="mb-3 max-w-2xl text-sm text-zinc-400">
        While it sleeps, a knowledge base turns notes into facts, merges duplicates and lets go of what nobody uses.
        {schedule && ` ${scheduleText(schedule)}`} Editors choose how often under Knowledge bases.
      </p>
      <div className="mb-3">
        <Controls allowed={steward} right="kb.manage" note="Only stewards of this knowledge base can start it by hand.">
          <Button onClick={run} disabled={busy}>
            {busy ? "Sleeping…" : "Run sleep cycle now"}
          </Button>
        </Controls>
      </div>
      <ErrorNote message={error} />
      {error && report === undefined && <Button onClick={load}>Try again</Button>}
      {report === null && <Empty>This knowledge base has not slept yet.</Empty>}
      {report && (
        <>
          <p className="mb-2 text-sm text-zinc-400">
            Last run {new Date(report.finished_at).toLocaleString("en-US")}: {report.status}
          </p>
          <table className="w-full text-left text-sm">
            <thead className="text-zinc-400">
              <tr>
                <th className="py-1 pr-4 font-normal">Step</th>
                <th className="py-1 pr-4 font-normal">Status</th>
                <th className="py-1 font-normal">Result</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(report.passes).map(([name, pass]) => (
                <tr key={name} className="border-t border-white/10 align-top">
                  <td className="py-1 pr-4">
                    {PASSES[name]?.label ?? name}
                    {PASSES[name] && <span className="block text-xs text-zinc-400">{PASSES[name].does}</span>}
                  </td>
                  <td className={pass.status === "ok" ? "py-1 pr-4 text-emerald-400" : "py-1 pr-4 text-red-400"}>
                    {pass.status}
                  </td>
                  <td className="py-1 text-zinc-400">{resultOf(pass)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

export default function LearningPage() {
  return <KbPage title="Learning">{(agentId) => <Learning key={agentId} agentId={agentId} />}</KbPage>;
}
