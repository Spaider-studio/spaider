"use client";

import { create } from "zustand";
import {
  getAgents,
  getGraph,
  getGraphClusters,
  getGraphStats,
  getMultiverseGraph,
} from "@/lib/api";
import { countKnowledge, isKnowledgeBase } from "@/lib/graphCounts";
import type {
  Agent,
  GraphCluster,
  GraphClusterEdge,
  GraphEdge,
  GraphNode,
  GraphStats,
} from "@/lib/types";

/**
 * Level-of-detail view mode for the graph canvas.
 *
 *  - "auto":     pick clusters when the graph is too large for full render
 *                (threshold = AUTO_CLUSTER_THRESHOLD nodes), otherwise full
 *  - "clusters": always render the aggregated cluster overview
 *  - "full":     always render every node (original behaviour)
 */
export type GraphViewMode = "auto" | "clusters" | "full";

/** Above this many nodes, "auto" falls back to cluster rendering. */
export const AUTO_CLUSTER_THRESHOLD = 1000;

/**
 * Hard cap on nodes passed to the force-graph physics engine.
 *
 * The d3-force simulation runs on the main thread. At 10k+ nodes it freezes
 * the browser; at 2k nodes the simulation converges in <2 s on mid-range
 * hardware.  This constant must stay ≤ the server-side `le=2000` guardrail so
 * the API never returns more nodes than we are willing to render.
 *
 * When the server returns more candidates than this limit (e.g. multiverse
 * mode), nodes are sorted by degree (highest first) before slicing so the
 * most-connected — and therefore most informative — nodes are always visible.
 * A `isTruncated` flag is set so the UI can show a banner.
 */
export const MAX_RENDER_NODES = 2000;

/**
 * Sort nodes by descending degree (in + out connections) and return the top N.
 * Edges are then filtered to only include edges whose both endpoints survived
 * the cut, preserving graph coherence.
 */
function applyRenderCap(
  rawNodes: GraphNode[],
  rawEdges: GraphEdge[],
  cap: number,
): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const drawnOnly = rawNodes.filter(isKnowledgeBase);
  if (rawNodes.length - drawnOnly.length <= cap) {
    return { nodes: rawNodes, edges: withBothEnds(rawEdges, rawNodes) };
  }

  // Build a degree map: count every edge endpoint appearance
  const degree = new Map<string, number>();
  for (const e of rawEdges) {
    const src = typeof e.source === "string" ? e.source : (e.source as GraphNode).id;
    const tgt = typeof e.target === "string" ? e.target : (e.target as GraphNode).id;
    degree.set(src, (degree.get(src) ?? 0) + 1);
    degree.set(tgt, (degree.get(tgt) ?? 0) + 1);
  }

  // Sort descending by degree, then slice to cap
  const sorted = rawNodes.filter((node) => !isKnowledgeBase(node)).sort(
    (a, b) => (degree.get(b.id) ?? 0) - (degree.get(a.id) ?? 0),
  );
  const nodes = [...sorted.slice(0, cap), ...drawnOnly];

  return { nodes, edges: withBothEnds(rawEdges, nodes) };
}

/** One edge to a node that is not there crashes the force-graph renderer, and with it the page. */
function withBothEnds(edges: GraphEdge[], nodes: GraphNode[]): GraphEdge[] {
  const ids = new Set(nodes.map((n) => n.id));
  return edges.filter((e) => {
    const src = typeof e.source === "string" ? e.source : (e.source as GraphNode).id;
    const tgt = typeof e.target === "string" ? e.target : (e.target as GraphNode).id;
    return ids.has(src) && ids.has(tgt);
  });
}

interface GraphState {
  nodes: GraphNode[];
  edges: GraphEdge[];
  clusters: GraphCluster[];
  clusterEdges: GraphClusterEdge[];
  totalNodeCount: number;
  selectedNode: GraphNode | null;
  highlightedIds: Set<string>;
  isLoading: boolean;
  error: string | null;
  /**
   * The knowledge base the whole app is looking at, chosen in one place (the
   * header, or the Studio's own picker). null = all of them (the Multiverse).
   */
  agentId: string | null;
  /** The knowledge bases the caller can see, loaded once and shared. */
  agents: Agent[];
  agentsError: string | null;
  /** Whether the list has been loaded, so that an empty one means that there are none. */
  agentsLoaded: boolean;
  stats: GraphStats | null;
  viewMode: GraphViewMode;
  /**
   * True when the received payload exceeded MAX_RENDER_NODES and was trimmed.
   * The UI should render a banner: "Showing top N of M nodes".
   */
  isTruncated: boolean;
  /** Raw total from the server before client-side render cap is applied. */
  serverNodeCount: number;

  // Actions
  /**
   * Fetch graph + clusters in one go and commit in a single set() call so the
   * canvas only re-renders once.  This prevents the double-layout that happened
   * when fetchGraph and fetchClusters completed at different times and each
   * independently wrote to the store.
   *
   * When `resetSelection` is true, selection + highlights are cleared in the
   * same set() — used by the toolbar Clear button so the canvas only rebuilds
   * once instead of twice (once for the clear, once for the refetch).
   */
  fetchAll: (resetSelection?: boolean) => Promise<void>;
  fetchStats: () => Promise<void>;
  setSelectedNode: (node: GraphNode | null) => void;
  highlightNodes: (ids: string[]) => void;
  clearHighlights: () => void;
  /** Records the choice and drops the old graph. Pages that show a graph load it themselves. */
  setAgentId: (id: string | null) => void;
  /** Loads the list once, however many components ask. `force` tries again after a failure. */
  loadAgents: (force?: boolean) => Promise<void>;
  setViewMode: (mode: GraphViewMode) => void;
  removeNode: (nodeId: string) => void;
  addNodes: (nodes: GraphNode[]) => void;
  addEdges: (edges: GraphEdge[]) => void;
}

// One request in flight, shared by everything that asks for the list.
let pendingAgents: Promise<void> | null = null;

export const useGraph = create<GraphState>((set, get) => ({
  nodes: [],
  edges: [],
  clusters: [],
  clusterEdges: [],
  totalNodeCount: 0,
  selectedNode: null,
  highlightedIds: new Set(),
  isLoading: false,
  error: null,
  agentId: null,
  agents: [],
  agentsError: null,
  agentsLoaded: false,
  stats: null,
  viewMode: "auto",
  isTruncated: false,
  serverNodeCount: 0,

  fetchAll: async (resetSelection = false) => {
    const id = get().agentId;
    set({ isLoading: true, error: null });
    try {
      // Fetch graph data and cluster data in parallel; clusters are only
      // available for specific agents (not multiverse).
      const [graphData, clusterData] = await Promise.all([
        id === null
          ? getMultiverseGraph(MAX_RENDER_NODES)
          : getGraph(id, MAX_RENDER_NODES),
        id !== null ? getGraphClusters(id).catch(() => null) : Promise.resolve(null),
      ]);

      // Apply the render cap before handing data to the physics engine.
      // Nodes are sorted by degree so the most-connected nodes are always
      // visible when the graph is trimmed.  Edges whose endpoints were pruned
      // are dropped to prevent dangling edge IDs crashing the renderer.
      const total = graphData.total_nodes ?? countKnowledge(graphData.nodes as GraphNode[], []).nodes;
      const { nodes, edges } = applyRenderCap(
        graphData.nodes as GraphNode[],
        graphData.edges as GraphEdge[],
        MAX_RENDER_NODES,
      );

      if (get().agentId !== id) return; // another one was chosen in the meantime

      // Single set() → single re-render → single canvas update → no double layout
      set({
        nodes,
        edges,
        clusters: clusterData?.clusters ?? [],
        clusterEdges: clusterData?.cluster_edges ?? [],
        totalNodeCount: clusterData?.total_nodes ?? total,
        // The server sends a part of a large graph, and says how large it is.
        isTruncated: total > countKnowledge(nodes, []).nodes,
        serverNodeCount: total,
        isLoading: false,
        ...(resetSelection
          ? { selectedNode: null, highlightedIds: new Set<string>() }
          : {}),
      });
    } catch (e) {
      if (get().agentId !== id) return; // about a knowledge base nobody looks at any more
      set({
        error: e instanceof Error ? e.message : "Failed to load graph",
        isLoading: false,
      });
    }
  },

  fetchStats: async () => {
    const id = get().agentId;
    if (id === null) return; // no per-agent stats in multiverse mode
    try {
      const stats = await getGraphStats(id);
      if (get().agentId === id) set({ stats });
    } catch {
      // Non-critical
    }
  },

  setSelectedNode: (node) => set({ selectedNode: node }),

  highlightNodes: (ids) => set({ highlightedIds: new Set(ids) }),

  clearHighlights: () => set({ highlightedIds: new Set() }),

  setViewMode: (mode) => set({ viewMode: mode }),

  setAgentId: (id) => {
    set({
      agentId: id,
      nodes: [],
      edges: [],
      clusters: [],
      clusterEdges: [],
      totalNodeCount: 0,
      selectedNode: null,
      stats: null,
      highlightedIds: new Set(),
      isTruncated: false,
      serverNodeCount: 0,
      error: null,
    });
  },

  loadAgents: async (force = false) => {
    if (!force && get().agentsLoaded) return;
    if (!pendingAgents || force) {
      pendingAgents = getAgents()
        .then((found) => {
          set({ agents: found, agentsError: null, agentsLoaded: true });
          // A choice that no longer exists must not stay selected.
          const chosen = get().agentId;
          if (chosen !== null && !found.some((agent) => agent.id === chosen)) get().setAgentId(null);
        })
        .catch((error: unknown) => {
          set({ agentsError: error instanceof Error ? error.message : "unknown error" });
        })
        .finally(() => {
          pendingAgents = null;
        });
    }
    await pendingAgents;
  },

  removeNode: (nodeId) =>
    set((state) => ({
      nodes: state.nodes.filter((n) => n.id !== nodeId),
      edges: state.edges.filter(
        (e) => e.source !== nodeId && e.target !== nodeId
      ),
      selectedNode:
        state.selectedNode?.id === nodeId ? null : state.selectedNode,
    })),

  addNodes: (newNodes) =>
    set((state) => {
      const existingIds = new Set(state.nodes.map((n) => n.id));
      const fresh = newNodes.filter((n) => !existingIds.has(n.id));
      return { nodes: [...state.nodes, ...fresh] };
    }),

  addEdges: (newEdges) =>
    set((state) => {
      const existingIds = new Set(state.edges.map((e) => e.id));
      const fresh = newEdges.filter((e) => !existingIds.has(e.id));
      return { edges: [...state.edges, ...fresh] };
    }),
}));
