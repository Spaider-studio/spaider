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
    <div className="flex h-dvh flex-col-reverse overflow-hidden bg-ground md:flex-row">
      <Sidebar />
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <Header />

        {/* Page header */}
        <div className="flex items-center gap-3 px-6 py-4 border-b border-line">
          <div className="w-8 h-8 rounded-lg bg-warn/10 border border-warn/15 flex items-center justify-center">
            <History className="w-4 h-4 text-warn" />
          </div>
          <div>
            <h1 className="text-2xl font-extrabold tracking-tight md:text-3xl">
              Audit log
            </h1>
            <p className="text-xs text-quiet">
              Everything that was added, asked and decided, and by whom
            </p>
          </div>
          {selectedRun && (
            <div className="ml-auto flex items-center gap-2">
              <span className="text-[10px] text-quiet px-2 py-1 bg-ink/3 rounded-lg border border-line">
                {eventLabel(selectedRun.last_type ?? "")}
              </span>
              <span className="text-[10px] text-quiet" title={selectedRun.workflow_id}>
                {events.length} {events.length === 1 ? "event" : "events"}
              </span>
            </div>
          )}
        </div>

        {/* Error banner */}
        {error && (
          <div className="mx-6 mt-3 px-4 py-2.5 bg-no/10 border border-no/15 rounded-lg text-xs text-no">
            {error}
          </div>
        )}

        {/* The audit store did not answer: this is only what Kafka still holds. */}
        {partial && !error && (
          <div
            role="status"
            className="mx-6 mt-3 px-4 py-2.5 bg-warn/10 border border-warn/15 rounded-lg text-xs text-warn"
          >
            The audit store did not answer, so this list shows only recent runs. Older runs may be missing. Try again
            in a moment.
          </div>
        )}

        {allowed === false && (
          <p role="note" className="px-6 py-4 text-sm text-quiet">
            {WHY_NOT["kb.audit"]}
          </p>
        )}

        {/* Three-panel layout */}
        <div className={allowed === false ? "hidden" : "flex min-h-0 flex-1 flex-col overflow-y-auto md:flex-row md:overflow-hidden"}>
          {/* Left: Workflow selector */}
          <div className="max-h-[45dvh] flex-shrink-0 overflow-y-auto border-b border-line bg-card md:max-h-none md:w-72 md:overflow-hidden md:border-b-0 md:border-r">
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
          <div className="min-h-24 flex-shrink-0 border-b border-line md:w-80 md:overflow-hidden md:border-b-0 md:border-r">
            <ReplayTimeline
              events={events}
              selectedEvent={selectedEvent}
              loading={loadingEvents}
              onSelectEvent={selectEvent}
            />
          </div>

          {/* Right: Event detail */}
          <div className="min-h-24 md:min-w-0 md:flex-1 md:overflow-hidden">
            <EventDetail event={selectedEvent} />
          </div>
        </div>
      </div>
    </div>
  );
}
