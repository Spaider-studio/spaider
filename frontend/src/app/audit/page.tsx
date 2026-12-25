"use client";

import { useEffect } from "react";
import { History } from "lucide-react";
import Sidebar from "@/components/layout/Sidebar";
import Header from "@/components/layout/Header";
import WorkflowSelector from "@/components/audit/WorkflowSelector";
import ReplayTimeline from "@/components/audit/ReplayTimeline";
import EventDetail from "@/components/audit/EventDetail";
import { useMe } from "@/hooks/useAccess";
import { useGraph } from "@/hooks/useGraph";
import { useReplay } from "@/hooks/useReplay";
import { WHY_NOT } from "@/lib/access";
import { eventLabel } from "@/lib/auditEvents";

export default function AuditPage() {
  const {
    runs,
    events,
    selectedRun,
    selectedEvent,
    loadingRuns,
    loadingEvents,
    partial,
    more,
    fetchMore,
    error,
    fetchRuns,
    selectRun,
    selectEvent,
  } = useReplay();

  // Which knowledge base is chosen in the header. Null is all of them.
  const agentId = useGraph((s) => s.agentId);

  const { me, failed } = useMe();
  const agent = useGraph((s) => s.agents.find((one) => one.id === agentId));
  // An auditor may not see the knowledge base itself, so one that is not in the list is asked for.
  const allowed = agentId ? (agent?.actions?.includes("kb.audit") ?? true) : failed || (me?.may_audit ?? (me ? true : undefined));

  useEffect(() => {
    if (allowed) void fetchRuns(agentId ?? undefined);
  }, [agentId, allowed, fetchRuns]);

  return (
    <div className="flex h-screen overflow-hidden bg-[#0A0A0F]">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 overflow-hidden">
        <Header />

        {/* Page header */}
        <div className="flex items-center gap-3 px-6 py-4 border-b border-[#2A2A35]">
          <div className="w-8 h-8 rounded-lg bg-[#F59E0B]/10 border border-[#F59E0B]/20 flex items-center justify-center">
            <History className="w-4 h-4 text-[#F59E0B]" />
          </div>
          <div>
            <h1 className="text-lg font-bold text-[#E4E4E7]">
              Audit log
            </h1>
            <p className="text-xs text-[#8B93A3]">
              Everything that was added, asked and decided, and by whom
            </p>
          </div>
          {selectedRun && (
            <div className="ml-auto flex items-center gap-2">
              <span className="text-[10px] text-[#8B93A3] px-2 py-1 bg-white/[0.03] rounded-lg border border-[#2A2A35]">
                {eventLabel(selectedRun.last_type ?? "")}
              </span>
              <span className="text-[10px] text-[#A1A1AA]" title={selectedRun.workflow_id}>
                {events.length} {events.length === 1 ? "event" : "events"}
              </span>
            </div>
          )}
        </div>

        {/* Error banner */}
        {error && (
          <div className="mx-6 mt-3 px-4 py-2.5 bg-[#EF4444]/10 border border-[#EF4444]/20 rounded-lg text-xs text-[#EF4444]">
            {error}
          </div>
        )}

        {/* The audit store did not answer: this is only what Kafka still holds. */}
        {partial && !error && (
          <div
            role="status"
            className="mx-6 mt-3 px-4 py-2.5 bg-[#F59E0B]/10 border border-[#F59E0B]/20 rounded-lg text-xs text-[#F59E0B]"
          >
            The audit store did not answer, so this list shows only recent runs. Older runs may be missing. Try again
            in a moment.
          </div>
        )}

        {allowed === false && (
          <p role="note" className="px-6 py-4 text-sm text-zinc-400">
            {WHY_NOT["kb.audit"]}
          </p>
        )}

        {/* Three-panel layout */}
        <div className={allowed === false ? "hidden" : "flex-1 flex overflow-hidden"}>
          {/* Left: Workflow selector */}
          <div className="w-72 flex-shrink-0 border-r border-[#2A2A35] bg-[#12121A]/50 overflow-hidden">
            <WorkflowSelector
              runs={runs}
              selectedRun={selectedRun}
              loading={loadingRuns}
              failed={Boolean(error) && runs.length === 0}
              onMore={more ? fetchMore : undefined}
              onSelectRun={selectRun}
            />
          </div>

          {/* Center: Timeline */}
          <div className="w-80 flex-shrink-0 border-r border-[#2A2A35] overflow-hidden">
            <ReplayTimeline
              events={events}
              selectedEvent={selectedEvent}
              loading={loadingEvents}
              onSelectEvent={selectEvent}
            />
          </div>

          {/* Right: Event detail */}
          <div className="flex-1 overflow-hidden">
            <EventDetail event={selectedEvent} />
          </div>
        </div>
      </div>
    </div>
  );
}
