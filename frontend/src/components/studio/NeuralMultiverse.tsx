"use client";

import { useEffect, useRef, useState, useCallback } from "react";
import { RefreshCw, Maximize2, X, Info, Zap } from "lucide-react";
import MultiverseCanvas, {
  type MultiverseCanvasHandle,
  type SwarmFocus,
} from "./MultiverseCanvas";
import AgentSidebar, { type AgentCluster } from "./AgentSidebar";
import SwarmDashboard from "./SwarmDashboard";
import { getMultiverseGraph } from "@/lib/api";
import { useGraph } from "@/hooks/useGraph";
import type { GraphNode, GraphEdge } from "@/lib/types";
import { countKnowledge, totalKnowledge } from "@/lib/graphCounts";
import { agentColor, cn, formatCount } from "@/lib/utils";
import { wash } from "@/lib/paint";

/** "1,983 of 5,190", or just "1,983" if that is all. */
const partOf = (part: number, all: number) =>
  all > part ? `${formatCount(part)} of ${formatCount(all)}` : formatCount(part);

// ---------------------------------------------------------------------------
// NeuralMultiverse — parent component
// ---------------------------------------------------------------------------

export default function NeuralMultiverse() {
  const canvasRef = useRef<MultiverseCanvasHandle>(null);

  const [nodes, setNodes] = useState<GraphNode[]>([]);
  const [edges, setEdges] = useState<GraphEdge[]>([]);

  // Single-agent micro focus
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null);
  // Dual-agent swarm focus
  const [selectedSwarm, setSelectedSwarm] = useState<SwarmFocus | null>(null);

  const [hoveredNode, setHoveredNode] = useState<GraphNode | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastRefresh, setLastRefresh] = useState<Date>(new Date());

  // Swarm query highlights from Zustand (separate concept: RAG result nodes)
  const { highlightedIds } = useGraph();

  // ------------------------------------------------------------------
  // Fetch multiverse graph data
  // ------------------------------------------------------------------
  const fetchData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const payload = await getMultiverseGraph(2000);
      setNodes(payload.nodes as GraphNode[]);
      setEdges(payload.edges as GraphEdge[]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "It could not be loaded");
    } finally {
      setLoading(false);
      setLastRefresh(new Date());
    }
  }, []);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  // ------------------------------------------------------------------
  // Derive agent cluster summaries
  // ------------------------------------------------------------------
  const agents: AgentCluster[] = (() => {
    const coreNodes = nodes.filter((n) => n.type === "agent_core");
    return coreNodes.map((core) => {
      const memberNodes = nodes.filter(
        (n) => n.type !== "agent_core" && n.agent_id === core.agent_id
      );
      const memberIds = new Set(memberNodes.map((n) => n.id));
      memberIds.add(core.id);
      const clusterEdges = edges.filter(
        (e) =>
          memberIds.has(e.source as string) &&
          memberIds.has(e.target as string) &&
          e.relation !== "BELONGS_TO_AGENT"
      );
      const all = totalKnowledge([core]);
      return {
        agentId: core.agent_id ?? core.id,
        name: core.label,
        nodeCount: all?.nodes ?? memberNodes.length,
        edgeCount: all?.edges ?? clusterEdges.length,
        color: agentColor(core.agent_id),
      };
    });
  })();

  // ------------------------------------------------------------------
  // Selection handlers — each clears the other focus mode
  // ------------------------------------------------------------------
  function handleSelectAgent(agentId: string | null) {
    setSelectedSwarm(null);
    setSelectedAgentId(agentId);
    if (agentId) {
      setTimeout(() => canvasRef.current?.focusAgent(agentId), 80);
    } else {
      canvasRef.current?.resetCamera();
    }
  }

  function handleSelectSwarm(swarm: SwarmFocus | null) {
    setSelectedAgentId(null);
    setSelectedSwarm(swarm);
    if (swarm) {
      setTimeout(
        () => canvasRef.current?.focusSwarm(swarm.source_id, swarm.target_id),
        80
      );
    } else {
      canvasRef.current?.resetCamera();
    }
  }

  function handleNodeClick(node: GraphNode) {
    setHoveredNode((prev) => (prev?.id === node.id ? null : node));
  }

  const drawn = countKnowledge(nodes, edges);
  const all = totalKnowledge(nodes) ?? drawn;

  // Resolve swarm banner names from loaded agents
  const swarmSourceCluster = selectedSwarm
    ? agents.find((a) => a.agentId === selectedSwarm.source_id)
    : null;
  const swarmTargetCluster = selectedSwarm
    ? agents.find((a) => a.agentId === selectedSwarm.target_id)
    : null;

  return (
    <div className="relative flex h-full w-full flex-col-reverse overflow-hidden bg-ground md:flex-row">
      {/* ------------------------------------------------------------------ */}
      {/* Left column: agent sidebar + swarm panel                            */}
      {/* ------------------------------------------------------------------ */}
      <div className="flex h-1/2 flex-shrink-0 flex-col overflow-y-auto md:h-full md:overflow-hidden">
        <div className="md:min-h-0 md:flex-1 md:overflow-hidden">
          <AgentSidebar
            agents={agents}
            selectedAgentId={selectedAgentId}
            selectedSwarm={selectedSwarm}
            totalNodes={all.nodes}
            totalEdges={all.edges}
            unavailable={loading || error !== null}
            onSelectAgent={handleSelectAgent}
            onSelectSwarm={handleSelectSwarm}
          />
        </div>

        <div
          className="border-t border-line bg-card md:max-h-[45vh] md:w-64 md:overflow-y-auto"
        >
          <div className="p-3">
            <SwarmDashboard />
          </div>
        </div>
      </div>

      {/* ------------------------------------------------------------------ */}
      {/* Canvas area                                                          */}
      {/* ------------------------------------------------------------------ */}
      {/* min-w-0 + overflow-hidden so flex-1 can actually shrink below the
          canvas's intrinsic content width on narrow browsers. Without this
          the canvas overflows past the viewport, pushing the top-right
          toolbar (Refresh / Overview) off-screen and making the cluster
          appear off-center because clientWidth reports the overflowed size
          while only part of the canvas is visible. */}
      <div className="relative flex-1 min-w-0 h-full overflow-hidden">
        <MultiverseCanvas
          ref={canvasRef}
          nodes={nodes}
          edges={edges}
          selectedAgentId={selectedAgentId}
          swarmFocus={selectedSwarm}
          highlightedIds={highlightedIds}
          onNodeClick={handleNodeClick}
        />

        {/* Loading overlay */}
        {loading && (
          <div className="absolute inset-0 flex items-center justify-center bg-ground z-10">
            <div className="flex flex-col items-center gap-3">
              <div className="w-10 h-10 rounded-full border-2 border-main/30 border-t-main animate-spin" />
              <p className="text-quiet text-sm">Loading all knowledge bases…</p>
            </div>
          </div>
        )}

        {/* Error banner */}
        {error && !loading && (
          <div role="alert" className="absolute top-16 left-1/2 -translate-x-1/2 z-20 bg-no/10 border border-no/30 text-no text-xs px-4 py-2 rounded-lg ">
            {error}
          </div>
        )}

        {/* Top-right toolbar */}
        <div className="absolute top-4 right-4 z-20 flex items-center gap-2">
          <button
            onClick={fetchData}
            disabled={loading}
            className="flex items-center gap-1.5 bg-card hover:bg-raised border border-line text-quiet hover:text-ink text-xs px-3 py-1.5 rounded-lg transition-colors disabled:opacity-40"
            title="Refresh"
          >
            <RefreshCw className={cn("w-3 h-3", loading && "animate-spin")} />
            Refresh
          </button>
          <button
            onClick={() => {
              handleSelectAgent(null);
              handleSelectSwarm(null);
            }}
            className="flex items-center gap-1.5 bg-card hover:bg-raised border border-line text-quiet hover:text-ink text-xs px-3 py-1.5 rounded-lg transition-colors"
            title="Reset camera to overview"
          >
            <Maximize2 className="w-3 h-3" />
            Overview
          </button>
        </div>

        {/* ── Single-agent focus banner ── */}
        {selectedAgentId && (() => {
          const cluster = agents.find((a) => a.agentId === selectedAgentId);
          if (!cluster) return null;
          return (
            <div className="absolute top-4 left-1/2 -translate-x-1/2 z-20">
              <div
                className="flex items-center gap-3 bg-card border rounded-xl px-4 py-2 shadow-xl"
                style={{ borderColor: wash(cluster.color, 40) }}
              >
                <span
                  className="w-2.5 h-2.5 rounded-full flex-shrink-0"
                  style={{
                    backgroundColor: cluster.color,
                  }}
                />
                <div>
                  <p className="text-ink text-sm font-semibold leading-tight">
                    {cluster.name}
                  </p>
                  <p className="text-quiet text-[10px]">
                    {formatCount(cluster.nodeCount)} nodes · {formatCount(cluster.edgeCount)} relations
                  </p>
                </div>
                <button
                  onClick={() => handleSelectAgent(null)}
                  className="ml-2 p-0.5 rounded hover:bg-ink/10 text-quiet hover:text-ink transition-colors"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          );
        })()}

        {/* ── Dual-agent swarm focus banner ── */}
        {selectedSwarm && swarmSourceCluster && swarmTargetCluster && (
          <div className="absolute top-4 left-1/2 -translate-x-1/2 z-20">
            <div className="flex items-center gap-3 bg-card border border-main/15 rounded-xl px-4 py-2 shadow-xl">
              <Zap className="w-3.5 h-3.5 text-main flex-shrink-0" />
              <div className="flex items-center gap-2">
                <span
                  className="w-2 h-2 rounded-full flex-shrink-0"
                  style={{
                    backgroundColor: swarmSourceCluster.color,
                  }}
                />
                <p className="text-ink text-sm font-semibold">
                  {swarmSourceCluster.name}
                </p>
                <span className="text-main text-xs font-bold">➔</span>
                <span
                  className="w-2 h-2 rounded-full flex-shrink-0"
                  style={{
                    backgroundColor: swarmTargetCluster.color,
                  }}
                />
                <p className="text-ink text-sm font-semibold">
                  {swarmTargetCluster.name}
                </p>
              </div>
              <p className="text-main text-[10px] ml-1">Shared connection</p>
              <button
                onClick={() => handleSelectSwarm(null)}
                className="ml-1 p-0.5 rounded hover:bg-ink/10 text-quiet hover:text-ink transition-colors"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        )}

        {/* Node detail tooltip */}
        {hoveredNode && (
          <div className="absolute bottom-6 right-6 z-20 w-72 bg-card border border-line rounded-xl p-4 shadow-2xl">
            <div className="flex items-start justify-between gap-2 mb-2">
              <div className="flex items-center gap-2">
                <span
                  className="w-2 h-2 rounded-full flex-shrink-0"
                  style={{ backgroundColor: agentColor(hoveredNode.agent_id) }}
                />
                <p className="text-ink font-semibold text-sm leading-tight truncate">
                  {hoveredNode.label}
                </p>
              </div>
              <button
                onClick={() => setHoveredNode(null)}
                className="p-0.5 text-quiet hover:text-ink transition-colors flex-shrink-0"
              >
                <X className="w-3 h-3" />
              </button>
            </div>
            <p className="text-[10px] text-main font-mono mb-2">
              {hoveredNode.type}
            </p>
            {!!hoveredNode.properties?.description && (
              <p className="text-quiet text-xs leading-relaxed line-clamp-3">
                {String(hoveredNode.properties.description)}
              </p>
            )}
            <div className="mt-2 pt-2 border-t border-line flex items-center gap-1.5">
              <Info className="w-3 h-3 text-quiet flex-shrink-0" />
              <p className="text-quiet text-[10px] truncate">
                Agent: {hoveredNode.agent_id ?? "—"}
              </p>
            </div>
          </div>
        )}

        {/* Bottom-left: status */}
        <div className="absolute bottom-3 left-3 z-10 text-quiet text-[10px] font-mono pointer-events-none">
          All knowledge bases · {partOf(drawn.nodes, all.nodes)} things · {partOf(drawn.edges, all.edges)} connections · refreshed{" "}
          {lastRefresh.toLocaleTimeString("en-US")}
        </div>
      </div>
    </div>
  );
}
