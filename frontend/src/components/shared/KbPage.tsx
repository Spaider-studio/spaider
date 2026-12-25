"use client";

import { useEffect } from "react";
import Link from "next/link";
import DashboardShell from "@/components/layout/DashboardShell";
import { useGraph } from "@/hooks/useGraph";

/**
 * A dashboard page scoped to one knowledge base.
 *
 * Which one is chosen in one place, the header, and shared by the whole app, so
 * this page has no picker of its own. If nothing is chosen yet (the header's "all
 * knowledge bases"), the first one is taken and recorded so the header agrees.
 */
export default function KbPage({
  title,
  children,
}: {
  title: string;
  children: (agentId: string) => React.ReactNode;
}) {
  const agents = useGraph((s) => s.agents);
  const agentsError = useGraph((s) => s.agentsError);
  const agentsLoaded = useGraph((s) => s.agentsLoaded);
  const chosen = useGraph((s) => s.agentId);
  const setAgentId = useGraph((s) => s.setAgentId);
  const loadAgents = useGraph((s) => s.loadAgents);

  useEffect(() => {
    void loadAgents();
  }, [loadAgents]);

  useEffect(() => {
    if (chosen === null && agents.length > 0) setAgentId(agents[0].id);
  }, [chosen, agents, setAgentId]);

  const current = agents.find((agent) => agent.id === chosen);

  return (
    <DashboardShell>
      <div className="flex-1 overflow-y-auto p-4 md:p-8">
        <div className="mb-4 flex flex-wrap items-baseline gap-3">
          <h1 className="text-2xl font-extrabold tracking-tight md:text-3xl">{title}</h1>
          {current && <span className="text-sm text-quiet">{current.name}</span>}
        </div>
        {agentsError ? (
          <div role="alert" className="text-sm text-no">
            <p>Could not load your knowledge bases: {agentsError}</p>
            <button
              onClick={() => void loadAgents(true)}
              className="mt-2 rounded border border-line px-3 py-1 text-ink"
            >
              Try again
            </button>
          </div>
        ) : current ? (
          children(current.id)
        ) : agentsLoaded && agents.length === 0 ? (
          <p className="text-sm text-quiet">
            There is no knowledge base you can open. Create one under{" "}
            <Link href="/agents" className="underline">
              Knowledge bases
            </Link>
            , or ask a steward to give you a role on theirs.
          </p>
        ) : null}
      </div>
    </DashboardShell>
  );
}
