"use client";

import { useEffect, useState } from "react";
import { useGraph } from "@/hooks/useGraph";
import type { WorkflowRun } from "@/lib/types";
import { cn } from "@/lib/utils";
import {
  CircleDot,
  Database,
  Search,
  UserCheck,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { eventKind, eventLabel, type EventKind } from "@/lib/auditEvents";

interface WorkflowSelectorProps {
  runs: WorkflowRun[];
  selectedRun: WorkflowRun | null;
  loading: boolean;
  /** Loading the list failed, so an empty list does not mean there are no runs. */
  failed?: boolean;
  onSelectRun: (run: WorkflowRun) => void;
  /** Loads older runs. Missing if there are none. */
  onMore?: () => void;
}

const KIND_STYLE: Record<EventKind, { icon: LucideIcon; color: string }> = {
  write: { icon: Database, color: "text-yes" },
  ask: { icon: Search, color: "text-main" },
  decide: { icon: UserCheck, color: "text-warn" },
  failed: { icon: XCircle, color: "text-no" },
  other: { icon: CircleDot, color: "text-quiet" },
};

/** What a run was, in words, and where its text came from. */
function titleOf(run: WorkflowRun): string {
  return eventLabel(run.last_type ?? "") + (run.source ? ` · ${run.source}` : "");
}

export default function WorkflowSelector({
  runs,
  selectedRun,
  loading,
  failed = false,
  onSelectRun,
  onMore,
}: WorkflowSelectorProps) {
  // Which knowledge base the list is for is chosen in the header; this component
  // only needs the names, to say whose run each one is.
  const agents = useGraph((s) => s.agents);
  const loadAgents = useGraph((s) => s.loadAgents);
  const [searchQuery, setSearchQuery] = useState("");

  useEffect(() => {
    void loadAgents();
  }, [loadAgents]);

  const kbName = (run: WorkflowRun) =>
    run.agent_name || agents.find((a) => a.id === run.agent_id)?.name || run.agent_id.slice(0, 8);

  const filtered = runs.filter((run) => {
    if (!searchQuery) return true;
    const q = searchQuery.toLowerCase();
    return (
      titleOf(run).toLowerCase().includes(q) ||
      kbName(run).toLowerCase().includes(q) ||
      run.by_name?.toLowerCase().includes(q) ||
      run.workflow_id.toLowerCase().includes(q)
    );
  });

  function formatTime(dateStr: string) {
    const d = new Date(dateStr);
    return d.toLocaleString("en-US", {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  return (
    <div className="flex flex-col h-full">
      {/* Filters */}
      <div className="p-3 border-b border-line space-y-2">
        <div className="relative">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-quiet" />
          <input
            type="text"
            aria-label="Search the loaded entries"
            placeholder="Search the loaded entries…"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="w-full pl-8 pr-3 py-1.5 bg-ground border border-line rounded-lg text-xs text-ink placeholder-quiet focus:outline-none focus:border-main/50 transition-colors"
          />
        </div>
      </div>

      {/* Run list */}
      <div className="flex-1 overflow-y-auto">
        {loading ? (
          <div className="flex items-center justify-center py-12">
            <div className="w-5 h-5 rounded-full border-2 border-main/30 border-t-main animate-spin" />
          </div>
        ) : filtered.length === 0 ? (
          <div className="text-center py-12 px-4">
            <p className="text-xs text-quiet">
              {failed
                ? "The run list could not be loaded. See the message above."
                : runs.length === 0
                  ? "Nothing happened yet. Entries appear here as soon as something is stored, asked or decided."
                  : "None of the loaded entries match."}
            </p>
          </div>
        ) : (
          <div className="flex flex-col">
            {filtered.map((run) => {
              const { icon: KindIcon, color } = KIND_STYLE[eventKind(run.last_type ?? "")];
              const active = selectedRun?.id === run.id;

              return (
                <button
                  key={run.id}
                  onClick={() => onSelectRun(run)}
                  className={cn(
                    "text-left px-3 py-2.5 border-b border-line transition-all",
                    active
                      ? "bg-main/10 border-l-2 border-l-main"
                      : "hover:bg-ink/3 border-l-2 border-l-transparent"
                  )}
                >
                  <div className="flex items-center gap-2 mb-1">
                    <KindIcon className={cn("w-3.5 h-3.5 flex-shrink-0", color)} />
                    <span className="text-xs font-medium text-ink truncate">
                      {titleOf(run)}
                    </span>
                  </div>
                  <div className="flex items-center gap-2 ml-5.5">
                    <span className="text-[10px] text-quiet">
                      {[run.by_name, kbName(run)].filter(Boolean).join(" · ")}
                    </span>
                    <span className="text-[10px] text-quiet">
                      {formatTime(run.finished_at ?? run.started_at)}
                    </span>
                    <span className="text-[10px] text-quiet">
                      {run.event_count} {run.event_count === 1 ? "event" : "events"}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        )}
        {onMore && !loading && (
          <button
            onClick={onMore}
            className="w-full px-3 py-2.5 text-xs text-main hover:bg-ink/3 transition-colors"
          >
            Load older entries
          </button>
        )}
      </div>
    </div>
  );
}
