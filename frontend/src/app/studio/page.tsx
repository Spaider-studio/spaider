"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useOrgMay } from "@/hooks/useAccess";
import { useGraph } from "@/hooks/useGraph";
import { useNarrow } from "@/hooks/useNarrow";
import GraphCanvas3D from "@/components/studio/GraphCanvas3D";
import GraphCanvas2D from "@/components/studio/GraphCanvas2D";
import IngestPanel from "@/components/studio/IngestPanel";
import QueryPanel from "@/components/studio/QueryPanel";
import FilterBar, { applyFilters, isFiltering, NO_FILTERS, typesOf, type Filters } from "@/components/studio/FilterBar";
import GraphLegend from "@/components/studio/GraphLegend";
import GraphStats from "@/components/studio/GraphStats";
import PartNotice from "@/components/studio/PartNotice";
import NodeDetailPanel from "@/components/studio/NodeDetailPanel";
import SwarmDashboard from "@/components/studio/SwarmDashboard";
import LivePheromoneStream from "@/components/studio/LivePheromoneStream";
import Sidebar from "@/components/layout/Sidebar";
import CommandPaletteHost from "@/components/layout/CommandPaletteHost";
import ModelNotice from "@/components/layout/ModelNotice";
import type { Agent } from "@/lib/types";
import { Layers, PanelLeft, RefreshCw, RotateCcw, Box, Grid2X2, X, ChevronDown, Globe2 } from "lucide-react";
import { countKnowledge } from "@/lib/graphCounts";
import { agentColor, cn, formatCount } from "@/lib/utils";
import type { GraphCluster, GraphClusterEdge, GraphEdge, GraphNode } from "@/lib/types";
import { AUTO_CLUSTER_THRESHOLD, type GraphViewMode } from "@/hooks/useGraph";

// ---------------------------------------------------------------------------
// AgentDropdown
// ---------------------------------------------------------------------------
function AgentDropdown({
  agents,
  agentId,
  onChange,
  overview,
}: {
  agents: Agent[];
  agentId: string | null;
  onChange: (id: string | null) => void;
  /** Whether all of them can be shown together. */
  overview: boolean;
}) {
  const [open, setOpen] = useState(false);
  const current = agents.find((a) => a.id === agentId);
  // Treat a stale / unknown non-null agentId as multiverse so the dropdown
  // never shows a raw UUID that doesn't match any real agent.
  const resolvedId = current ? agentId : null;
  const label = resolvedId === null ? (overview ? "All knowledge bases" : "Choose a knowledge base") : current!.name;

  return (
    <div className="relative">
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-2 px-3 py-1.5 bg-white/5 border border-white/10 rounded-lg text-xs text-white/70 hover:border-white/20 hover:text-white transition-all"
      >
        {resolvedId === null ? (
          <Globe2 className="w-3 h-3 text-cyan-400" />
        ) : (
          <span
            className="w-2 h-2 rounded-full flex-shrink-0"
            style={{ background: agentColor(agentId!) }}
          />
        )}
        <span className="max-w-[90px] truncate sm:max-w-[120px]">{label}</span>
        <ChevronDown className={cn("w-3 h-3 transition-transform", open && "rotate-180")} />
      </button>

      {open && (
        <div className="absolute top-full mt-1 right-0 w-52 max-h-[60vh] overflow-y-auto bg-[#0d0d14] border border-white/10 rounded-xl shadow-2xl z-[60] backdrop-blur-md">
          {/* Multiverse option */}
          {overview && <button
            onClick={() => { onChange(null); setOpen(false); }}
            className={cn(
              "w-full flex items-center gap-2 px-3 py-2 text-xs transition-colors",
              resolvedId === null ? "bg-cyan-500/15 text-cyan-300" : "text-white/60 hover:bg-white/5 hover:text-white"
            )}
          >
            <Globe2 className="w-3.5 h-3.5 text-cyan-400" />
            <span>All knowledge bases</span>
          </button>}

          <div className="border-t border-white/5 my-1" />

          {/* Agent list */}
          {agents.map((a) => (
            <button
              key={a.id}
              onClick={() => { onChange(a.id); setOpen(false); }}
              className={cn(
                "w-full flex items-center gap-2 px-3 py-2 text-xs transition-colors",
                agentId === a.id ? "bg-white/10 text-white" : "text-white/60 hover:bg-white/5 hover:text-white"
              )}
            >
              <span
                className="w-2 h-2 rounded-full flex-shrink-0"
                style={{ background: agentColor(a.id) }}
              />
              <span className="truncate flex-1 text-left">{a.name}</span>
              {agentId === a.id && <span className="text-white/55 text-[10px]">active</span>}
            </button>
          ))}

          {agents.length === 0 && (
            <p className="px-3 py-2 text-xs text-white/55">No knowledge bases yet</p>
          )}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// LOD mode toggle — three-state: auto / clusters / full
// ---------------------------------------------------------------------------
function LODToggle({
  mode,
  resolved,
  onChange,
  totalNodeCount,
}: {
  mode: GraphViewMode;
  resolved: "clusters" | "full";
  onChange: (m: GraphViewMode) => void;
  totalNodeCount: number;
}) {
  const tooltip =
    mode === "auto"
      ? `Auto · now showing ${resolved === "full" ? "everything" : "groups"} (${formatCount(totalNodeCount)} things)`
      : mode === "clusters"
      ? "Groups: one ball for each type"
      : "Everything, one by one";

  return (
    <div
      title={tooltip}
      className="flex items-center bg-white/5 border border-white/10 rounded-lg overflow-hidden"
    >
      <button
        onClick={() => onChange("auto")}
        className={cn(
          "flex items-center gap-1 px-2.5 py-1.5 text-[11px] transition-colors",
          mode === "auto" ? "bg-cyan-500/20 text-cyan-300" : "text-white/55 hover:text-white/70"
        )}
      >
        Auto
      </button>
      <button
        onClick={() => onChange("clusters")}
        className={cn(
          "px-2.5 py-1.5 text-[11px] transition-colors",
          mode === "clusters" ? "bg-cyan-500/20 text-cyan-300" : "text-white/55 hover:text-white/70"
        )}
      >
        Cluster
      </button>
      <button
        onClick={() => onChange("full")}
        className={cn(
          "px-2.5 py-1.5 text-[11px] transition-colors",
          mode === "full" ? "bg-cyan-500/20 text-cyan-300" : "text-white/55 hover:text-white/70"
        )}
      >
        Full
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------
/**
 * Convert cluster payload to GraphNode/GraphEdge shapes so the existing
 * 3D canvas can render them without a second code path.  The synthetic
 * nodes keep `type === "CLUSTER"`; GraphCanvas3D recognises that flag
 * to size the sphere by member count and attach a count sprite.
 */
function clustersToGraphData(
  clusters: GraphCluster[],
  clusterEdges: GraphClusterEdge[],
): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const nodes: GraphNode[] = clusters.map((c) => ({
    id: c.id,
    label: c.label,
    type: "CLUSTER" as GraphNode["type"],
    properties: {
      node_count: c.node_count,
      sample_node_ids: c.sample_node_ids,
      original_type: c.type,
    },
  }));

  const edges: GraphEdge[] = clusterEdges.map((e) => ({
    id: e.id,
    source: e.source_cluster_id,
    target: e.target_cluster_id,
    source_id: e.source_cluster_id,
    target_id: e.target_cluster_id,
    relation: `${e.count}`,
    type: "CLUSTER_EDGE",
    properties: { count: e.count },
    utility_weight: Math.min(1 + Math.log10(Math.max(1, e.count)), 3),
  }));

  return { nodes, edges };
}

export default function StudioPage() {
  const {
    nodes, edges, fetchAll, fetchStats,
    clusters, clusterEdges, totalNodeCount,
    selectedNode, setSelectedNode,
    highlightedIds, isLoading,
    agentId, setAgentId,
    agents, agentsLoaded, loadAgents,
    viewMode, setViewMode,
    isTruncated, serverNodeCount, error,
  } = useGraph();

  const [is3D, setIs3D] = useState(true);
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);

  // Detail panel visibility is derived from `selectedNode` so the two can never
  // drift out of sync (clearing selection or refreshing closes the panel
  // automatically — no ghost shell left behind).
  const detailOpen = selectedNode !== null;

  // Choosing a knowledge base only records the choice; this page is the one that
  // shows a graph, so it loads one, now and whenever the choice changes.
  // All of them at once is for administrators. Everyone else starts with their first one.
  const overview = useOrgMay("org.admin");
  const ready = agentId !== null || overview === true;
  useEffect(() => {
    if (!ready) return;
    fetchAll();
    fetchStats();
  }, [agentId, ready, fetchAll, fetchStats]);

  useEffect(() => {
    if (overview === false && agentId === null && agents.length > 0) setAgentId(agents[0].id);
  }, [overview, agentId, agents, setAgentId]);

  useEffect(() => {
    void loadAgents();
  }, [loadAgents]);

  async function handleRefresh() {
    await fetchAll();
    fetchStats(); // non-blocking — stats panel update doesn't affect canvas
  }

  async function handleClear() {
    // Reset view state, then fetch with `resetSelection` so the data update
    // and the selection/highlight clear land in the SAME zustand set() call.
    // That collapses what used to be two canvas rebuilds (one for clearing,
    // one for the refetch) into a single rebuild.
    setFilters(NO_FILTERS);
    setViewMode("auto");
    await fetchAll(true);
    fetchStats();
  }

  // Resolve "auto" to the concrete mode: cluster when the agent's graph has
  // more than AUTO_CLUSTER_THRESHOLD nodes (totalNodeCount from /graph/clusters
  // is the authoritative count — nodes.length is capped by the paginated
  // /graph endpoint and would misclassify large graphs).
  const resolvedMode: "clusters" | "full" =
    viewMode === "auto"
      ? totalNodeCount > AUTO_CLUSTER_THRESHOLD && clusters.length > 0
        ? "clusters"
        : "full"
      : viewMode;

  const showClusters = resolvedMode === "clusters" && clusters.length > 0 && agentId !== null;

  const types = useMemo(() => typesOf(nodes), [nodes]);

  function handleNodeClick(node: GraphNode) {
    // Clicking a cluster drills down to full view so the user can inspect
    // individual members.  Filters get pre-populated so the drill-in is
    // scoped to that cluster's original type.
    if (node.type === "CLUSTER") {
      const originalType = (node.properties as { original_type?: string } | undefined)?.original_type;
      if (originalType) {
        setFilters((prev) => ({ ...prev, hiddenTypes: new Set(types.filter((type) => type !== originalType)) }));
      }
      setViewMode("full");
      return;
    }
    setSelectedNode(node);
  }

  // Memoised so transient store updates that don't touch graph data
  // (isLoading flips during fetchAll, stats updates from fetchStats, etc.)
  // don't change the array reference passed to the canvas — which would
  // otherwise re-trigger its useEffect and force a full graph rebuild on
  // every refresh / stats tick.
  const canvasData = useMemo(
    () =>
      showClusters
        ? clustersToGraphData(clusters, clusterEdges)
        : { nodes, edges },
    [showClusters, clusters, clusterEdges, nodes, edges],
  );

  const displayNodes = useMemo(
    () => (showClusters ? canvasData.nodes : applyFilters(canvasData.nodes, filters)),
    [canvasData.nodes, showClusters, filters]
  );

  const displayEdges = useMemo(() => {
    // No filter applied → return canvas edges unchanged (stable reference).
    if (displayNodes === canvasData.nodes) return canvasData.edges;
    const visible = new Set(displayNodes.map((n) => n.id));
    return canvasData.edges.filter(
      (e) => visible.has(e.source as string) && visible.has(e.target as string),
    );
  }, [displayNodes, canvasData]);

  const count = showClusters
    ? { nodes: displayNodes.length, edges: displayEdges.length }
    : countKnowledge(displayNodes, displayEdges);
  const filteredOut = !showClusters && nodes.length > 0 && isFiltering(filters);

  // On a phone there is room for the panel or for the picture. Asking comes first.
  const narrow = useNarrow();
  const [panelOpen, setPanelOpen] = useState(true);
  // Ask every knowledge base the person can open, not only the chosen one.
  const [everywhere, setEverywhere] = useState(false);

  // The panels lie over the graph. It is fitted into what is left, and again when something else is shown.
  const covered = useMemo(
    () => ({ left: panelOpen && !narrow ? 285 : 0, right: detailOpen && !narrow ? 320 : 0, top: 40, bottom: isTruncated && !showClusters ? 110 : 64 }),
    [detailOpen, isTruncated, showClusters, panelOpen, narrow]
  );
  const shown = [agentId, showClusters, filters.search, ...filters.hiddenTypes].join("|");

  const whyEmpty = (
    <>
      <p className="text-white/50 text-sm mb-1 font-medium">
        {error ? "The memory could not be loaded" : filteredOut ? "Nothing matches the filters" : "Nothing here yet"}
      </p>
      {error ? (
        <p role="alert" className="text-white/55 text-xs">
          {error}
          {agentId === null && " Choose a knowledge base at the top."}
        </p>
      ) : filteredOut ? (
        <button onClick={() => setFilters(NO_FILTERS)} className="text-cyan-400 hover:text-cyan-300 text-xs underline">
          Show everything
        </button>
      ) : agentId === null && agents.length === 0 ? (
        <p className="text-white/55 text-xs">
          There is no knowledge base yet.{" "}
          <a href="/agents" className="text-cyan-400 hover:text-cyan-300 underline underline-offset-2">
            Create the first one
          </a>
        </p>
      ) : (
        <p className="text-white/55 text-xs">
          {agentId === null
            ? "Choose a knowledge base to add something."
            : "Add a text in the left panel, or let your agent write."}{" "}
          <Link href="/start" className="text-cyan-400 hover:text-cyan-300 underline underline-offset-2">
            First steps
          </Link>
        </p>
      )}
    </>
  );
  // With nothing to ask or no way to load it, saying so comes first, also where the panel covers the picture.
  const noneYet = agentsLoaded && agents.length === 0;
  const stuck = displayNodes.length === 0 && !isLoading && (error !== null || noneYet);
  const askAll = agentId === null ? overview === true : everywhere && agents.length > 1;

  return (
    <div className="flex h-screen overflow-hidden bg-[#050508]">
      <Sidebar />
      <CommandPaletteHost />

      <div className="flex min-w-0 flex-1 flex-col">
        <ModelNotice />
        <div className="flex-1 relative overflow-hidden">
          {/* ── Full-bleed graph canvas ── */}
          <div className="absolute inset-0">
            {displayNodes.length === 0 && !isLoading ? (
              <div className="absolute inset-0 flex items-center justify-center">
                <div className="text-center">
                  <div className="w-20 h-20 rounded-2xl bg-white/5 border border-white/10 backdrop-blur-md flex items-center justify-center mx-auto mb-5 shadow-2xl">
                    <svg viewBox="0 0 24 24" className="w-10 h-10 text-white/55" fill="none" stroke="currentColor" strokeWidth="1">
                      <circle cx="12" cy="12" r="10" /><circle cx="12" cy="12" r="6" /><circle cx="12" cy="12" r="2" />
                      <line x1="12" y1="2" x2="12" y2="22" /><line x1="2" y1="12" x2="22" y2="12" />
                      <line x1="4.9" y1="4.9" x2="19.1" y2="19.1" /><line x1="19.1" y1="4.9" x2="4.9" y2="19.1" />
                    </svg>
                  </div>
                  {whyEmpty}
                </div>
              </div>
            ) : is3D ? (
              <GraphCanvas3D nodes={displayNodes} edges={displayEdges} onNodeClick={handleNodeClick} highlightedIds={highlightedIds} selectedNodeId={selectedNode?.id ?? null} covered={covered} shown={shown} />
            ) : (
              <GraphCanvas2D nodes={displayNodes} edges={displayEdges} onNodeClick={handleNodeClick} highlightedIds={highlightedIds} covered={covered} shown={shown} />
            )}
          </div>

          <GraphLegend nodes={displayNodes} is3D={is3D} left={covered.left} />

          {isTruncated && !showClusters && displayNodes.length > 0 && (
            <PartNotice
              loaded={countKnowledge(nodes, []).nodes}
              total={serverNodeCount}
              overview={agentId === null}
              filtering={isFiltering(filters)}
            />
          )}

          {/* ── Toolbar ── */}
          <div className="absolute top-0 left-0 right-0 h-10 z-20 backdrop-blur-md bg-black/40 border-b border-white/10 flex items-center px-2 gap-2 md:px-4 md:gap-3">
            <button
              onClick={() => setPanelOpen(!panelOpen)}
              aria-expanded={panelOpen}
              className="flex items-center gap-1.5 whitespace-nowrap rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/70 hover:text-white"
            >
              <PanelLeft className="h-3 w-3" />
              {narrow ? (panelOpen ? "Picture" : "Ask and add") : panelOpen ? "Hide panel" : "Show panel"}
            </button>
            <div className="hidden items-center gap-1.5 text-xs text-white/55 lg:flex">
              <Layers className="w-3.5 h-3.5" />
              <span className="text-blue-400 font-mono font-medium">{formatCount(count.nodes)}</span>
              <span>{showClusters ? "groups" : "things"}</span>
              <span className="text-white/55 mx-0.5">/</span>
              <span className="text-emerald-400 font-mono font-medium">{formatCount(count.edges)}</span>
              <span>connections</span>
              {showClusters && totalNodeCount > 0 && (
                <>
                  <span className="text-white/55 mx-0.5">·</span>
                  <span className="text-purple-400/80">
                    {formatCount(totalNodeCount)} things in total
                  </span>
                </>
              )}
              {isTruncated && !showClusters && (
                <>
                  <span className="text-white/55 mx-0.5">·</span>
                  <span
                    className="text-amber-400/80"
                    title={`This memory has ${formatCount(serverNodeCount)} things. A part of them is loaded, with the connections between them.`}
                  >
                    of {formatCount(serverNodeCount)} in total
                  </span>
                </>
              )}
              {highlightedIds.size > 0 && (
                <><span className="text-white/55 mx-0.5">·</span><span className="text-amber-400">{highlightedIds.size} highlighted</span></>
              )}
            </div>

            <div className="flex-1" />

            {/* Agent selector */}
            <AgentDropdown agents={agents} agentId={agentId} onChange={setAgentId} overview={overview === true} />

            {/* LOD mode toggle (hidden in multiverse — cross-agent view has its own aggregation) */}
            {agentId !== null && !narrow && (
              <LODToggle
                mode={viewMode}
                resolved={resolvedMode}
                onChange={setViewMode}
                totalNodeCount={totalNodeCount}
              />
            )}

            {/* 2D/3D toggle */}
            <div className={cn("flex items-center bg-white/5 border border-white/10 rounded-lg overflow-hidden", narrow && "hidden")}>
              <button onClick={() => setIs3D(true)} className={cn("flex items-center gap-1.5 px-3 py-1.5 text-xs transition-colors", is3D ? "bg-violet-500/20 text-violet-300" : "text-white/55 hover:text-white/70")}>
                <Box className="w-3 h-3" />3D
              </button>
              <button onClick={() => setIs3D(false)} className={cn("flex items-center gap-1.5 px-3 py-1.5 text-xs transition-colors", !is3D ? "bg-violet-500/20 text-violet-300" : "text-white/55 hover:text-white/70")}>
                <Grid2X2 className="w-3 h-3" />2D
              </button>
            </div>

            <button onClick={handleRefresh} disabled={isLoading} className="hidden md:flex items-center gap-1.5 px-3 py-1.5 bg-white/5 border border-white/10 rounded-lg text-xs text-white/50 hover:text-white/80 hover:border-white/20 transition-all disabled:opacity-40 backdrop-blur-sm">
              <RefreshCw className={cn("w-3 h-3", isLoading && "animate-spin")} />Refresh
            </button>
            <button onClick={handleClear} disabled={isLoading} className="hidden md:flex items-center gap-1.5 px-3 py-1.5 bg-white/5 border border-white/10 rounded-lg text-xs text-white/50 hover:text-white hover:border-white/20 transition-all backdrop-blur-sm disabled:opacity-40">
              <RotateCcw className="w-3 h-3" />Reset view
            </button>
          </div>

          {/* ── Left panel ── */}
          <div
            hidden={!panelOpen}
            className="absolute top-10 left-0 bottom-0 z-10 w-full overflow-y-auto border-r border-white/10 bg-black/90 backdrop-blur-md md:w-[285px] md:bg-black/50"
          >
            <div className="flex flex-col divide-y divide-white/5">
              {narrow && stuck && <div className="p-4">{whyEmpty}</div>}
              <div className="flex flex-col gap-3 p-4">
                {agentId !== null && agents.length > 1 && (
                  <div role="group" aria-label="Where to look" className="flex gap-0.5 rounded-lg border border-white/10 bg-white/5 p-0.5 text-xs">
                    {[false, true].map((all) => (
                      <button
                        key={String(all)}
                        aria-pressed={everywhere === all}
                        onClick={() => setEverywhere(all)}
                        className={cn("flex-1 rounded-md py-1", everywhere === all ? "bg-white/10 text-white" : "text-white/55 hover:text-white")}
                      >
                        {all ? "All I can open" : "This one"}
                      </button>
                    ))}
                  </div>
                )}
                {askAll ? <SwarmDashboard /> : <QueryPanel />}
              </div>
              {!noneYet && <div className="p-4"><IngestPanel agentId={agentId} /></div>}
              <div className="p-4"><FilterBar types={types} filters={filters} onChange={setFilters} /></div>
              <div className="p-4"><GraphStats /></div>
              {overview && <div className="p-4"><LivePheromoneStream /></div>}
            </div>
          </div>

          {/* ── Right detail panel ── */}
          <div className={cn(
            "absolute top-10 right-0 bottom-0 z-10 backdrop-blur-md bg-black/50 border-l border-white/10 overflow-y-auto transition-all duration-300",
            detailOpen ? "w-full bg-black/90 md:w-[320px] md:bg-black/50" : "w-0 overflow-hidden border-l-0"
          )}>
            {selectedNode && detailOpen && (
              <div className="p-4">
                <div className="flex items-center justify-between mb-3">
                  <span className="text-xs font-semibold text-white/55 uppercase tracking-wider">Details</span>
                  <button onClick={() => setSelectedNode(null)} className="text-white/55 hover:text-white/70 transition-colors">
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
                <NodeDetailPanel node={selectedNode} />
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
