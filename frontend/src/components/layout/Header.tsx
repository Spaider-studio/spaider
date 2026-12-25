"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Search, ChevronRight, Command } from "lucide-react";
import { useGraph } from "@/hooks/useGraph";
import { cn } from "@/lib/utils";
import ModelNotice from "./ModelNotice";
import CommandPalette from "./CommandPalette";
import { type Page, whereIs } from "./places";
import { useCommandShortcut } from "./useCommandShortcut";

/** The pages that belong together, one click apart. */
function Tabs({ pages, pathname }: { pages: Page[]; pathname: string }) {
  return (
    <nav aria-label="Pages" className="flex flex-shrink-0 gap-1 overflow-x-auto border-b border-line bg-card px-3">
      {pages.map((page) => {
        const here = pathname.startsWith(page.href);
        return (
          <Link
            key={page.href}
            href={page.href}
            aria-current={here ? "page" : undefined}
            className={cn(
              "whitespace-nowrap border-b-2 px-3 py-2.5 text-sm",
              here ? "border-main text-ink" : "border-transparent text-quiet hover:text-ink"
            )}
          >
            {page.label}
          </Link>
        );
      })}
    </nav>
  );
}

export default function Header() {
  const pathname = usePathname();
  const agentId = useGraph((s) => s.agentId);
  const setAgentId = useGraph((s) => s.setAgentId);
  const agents = useGraph((s) => s.agents);
  const loadAgents = useGraph((s) => s.loadAgents);
  const [cmdOpen, setCmdOpen] = useState(false);

  const { place } = whereIs(pathname);

  useEffect(() => {
    void loadAgents();
  }, [loadAgents]);

  useCommandShortcut(useCallback(() => setCmdOpen((value) => !value), []));

  return (
    <>
      <header className="h-12 border-b border-line bg-card flex items-center px-4 gap-2 sm:gap-4 flex-shrink-0 z-10">
        {/* Breadcrumb */}
        <div className="flex items-center gap-1.5 text-sm text-quiet">
          <span className="hidden text-quiet sm:inline">SpAIder</span>
          <ChevronRight className="hidden w-3.5 h-3.5 sm:block" />
          <span className="whitespace-nowrap text-ink font-medium">{place?.label ?? "First steps"}</span>
        </div>

        <div className="flex-1" />

        {/* The one place to choose which knowledge base the whole app looks at. */}
        {agents.length > 1 ? (
          <label className="flex items-center gap-2 text-xs text-quiet">
            <span className="hidden sm:inline">Knowledge base</span>
            <select
              aria-label="Knowledge base"
              value={agentId ?? ""}
              onChange={(e) => setAgentId(e.target.value || null)}
              className="max-w-32 truncate bg-raised border border-line text-ink text-xs sm:max-w-64 rounded-lg px-2.5 py-1.5 focus:outline-none focus:border-main/50"
            >
              <option value="">All knowledge bases</option>
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
            </select>
          </label>
        ) : agents.length === 1 ? (
          <div className="flex items-center gap-1.5 text-xs text-quiet">
            <span className="text-quiet">Knowledge base:</span>
            <span className="text-main">{agents[0].name}</span>
          </div>
        ) : null}

        {/* Search / Command palette trigger */}
        <button
          onClick={() => setCmdOpen(true)}
          className="hidden md:flex items-center gap-2 bg-raised hover:bg-line border border-line rounded-lg px-3 py-1.5 text-xs text-quiet hover:text-quiet transition-colors"
        >
          <Search className="w-3.5 h-3.5" />
          <span>Search</span>
          <div className="flex items-center gap-0.5">
            <Command className="w-3 h-3" />
            <span>K</span>
          </div>
        </button>
      </header>
      {place && place.pages.length > 1 && <Tabs pages={place.pages} pathname={pathname} />}
      <ModelNotice />

      <CommandPalette open={cmdOpen} onClose={() => setCmdOpen(false)} />
    </>
  );
}
