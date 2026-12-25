"use client";

import { useEffect, useRef, useCallback } from "react";
import { createRoot } from "react-dom/client";
import type { GraphNode, GraphEdge } from "@/lib/types";
import { flatFit, gather, hasPlace, NameLayer, NOTHING_COVERED, type DrawnNode, type Inset, type Placed } from "@/lib/graphView";
import { paint } from "@/lib/paint";
import { useDark } from "@/hooks/useDark";
import { graphColor } from "@/lib/utils";

type Look = { x: number; y: number; zoom: number };

/** The part of the library that is used here. */
interface View {
  centerAt(): { x: number; y: number };
  centerAt(x: number, y: number, milliseconds: number): void;
  zoom(): number;
  zoom(scale: number, milliseconds: number): void;
  graph2ScreenCoords(x: number, y: number): { x: number; y: number };
  d3Force(name: string, force: unknown): void;
}

interface Props {
  nodes: GraphNode[];
  edges: GraphEdge[];
  onNodeClick?: (node: GraphNode) => void;
  highlightedIds?: Set<string>;
  /** What lies over the canvas at its sides. The graph is fitted into the rest. */
  covered?: Inset;
  /** What is shown, such as the knowledge base and the filters. When it changes, the graph is fitted again. */
  shown?: string;
}

export default function GraphCanvas2D({
  nodes,
  edges,
  onNodeClick,
  highlightedIds = new Set(),
  covered = NOTHING_COVERED,
  shown = "",
}: Props) {
  const dark = useDark();
  const containerRef = useRef<HTMLDivElement>(null);
  const namesRef = useRef<HTMLDivElement>(null);
  const coveredRef = useRef(covered);
  const fitRef = useRef(() => {});
  // Everything stays in view until somebody moves it, and again when something else is shown.
  const followRef = useRef(true);
  // The canvas is made anew when a highlight changes. What was where, and what one looked at, stays.
  const placesRef = useRef(new Map<string, { x: number; y: number }>());
  const viewRef = useRef<Look | null>(null);

  const buildData = useCallback(() => ({
    nodes: nodes.map((n) => {
      // agent_core gets a fixed, modest size — it's connected to every node in
      // its agent (via BELONGS_TO_AGENT) so the connection-count formula would
      // make it dwarf the canvas. Other nodes scale with their real connections,
      // capped so a single hub can't dominate.
      const connections = edges.filter((e) => e.source === n.id || e.target === n.id).length;
      const size = (n.type as string) === "agent_core" ? 10 : Math.min(5 + connections * 0.5, 16);
      const dimmed = highlightedIds.size > 0 && !highlightedIds.has(n.id);
      return {
        ...n,
        ...placesRef.current.get(n.id),
        fx: n.fx ?? undefined,
        fy: n.fy ?? undefined,
        __color: paint(dimmed ? "var(--graph-dim)" : graphColor(n)),
        __dimmed: dimmed,
        __size: size,
      };
    }),
    links: edges.map((e) => ({
      ...e,
      source: e.source,
      target: e.target,
    })),
  }), [nodes, edges, highlightedIds]);

  // A panel that opens covers a part of the graph.
  useEffect(() => {
    coveredRef.current = covered;
    if (followRef.current) fitRef.current();
  }, [covered]);

  useEffect(() => {
    followRef.current = true;
    if (namesRef.current) delete namesRef.current.dataset.settled;
  }, [shown]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    let mounted = true;
    let drawn: ReturnType<typeof createRoot> | null = null;
    let sizes: ResizeObserver | null = null;
    const takeView = () => {
      followRef.current = false;
    };
    container.addEventListener("pointerdown", takeView);
    container.addEventListener("wheel", takeView, { passive: true });

    import("react-force-graph-2d").then((mod) => {
      if (!mounted || !container) return;
      const ForceGraph2D = mod.default;

      container.innerHTML = "";
      const elem = document.createElement("div");
      container.appendChild(elem);
      const root = createRoot(elem);
      drawn = root;
      const data = buildData();
      const all: DrawnNode[] = data.nodes;
      const names = namesRef.current && new NameLayer(namesRef.current);
      let graph: View | null = null;

      const look = ({ x, y, zoom }: Look) => {
        graph?.centerAt(x, y, 0);
        graph?.zoom(zoom, 0);
      };
      const fit = () => {
        const points = all.filter(hasPlace);
        if (points.length > 0) look(flatFit(points, container.clientWidth, container.clientHeight, coveredRef.current));
      };
      fitRef.current = fit;
      const afterFrame = () => {
        if (!graph) return;
        const view = graph;
        const zoom = view.zoom();
        viewRef.current = { ...view.centerAt(), zoom };
        const seen: Placed[] = all.filter(hasPlace).map(({ id, type, label, x, y, __dimmed, __size }) => {
          placesRef.current.set(id, { x, y });
          return { id, type, label: __dimmed ? "" : label, radius: __size * zoom, ...view.graph2ScreenCoords(x, y) };
        });
        names?.draw(seen, container.clientWidth, container.clientHeight, coveredRef.current);
      };
      const taken = (found: View | null) => {
        if (!found || graph === found) return;
        graph = found;
        graph.d3Force("gather", gather(0.12));
        if (!followRef.current && viewRef.current) look(viewRef.current);
      };

      const draw = () => root.render(
        <ForceGraph2D
          ref={taken as never}
          graphData={data}
          width={container.clientWidth}
          height={container.clientHeight}
          backgroundColor={paint("var(--ground)")}
          nodeLabel={(n) => `${n.label} (${n.type})`}
          nodeColor={(n) => n.__color}
          nodeVal={(n) => n.__size}
          linkColor={() => paint("var(--graph-link)")}
          linkDirectionalArrowLength={4}
          linkDirectionalArrowRelPos={0.9}
          linkLabel={(l) => l.relation}
          onNodeClick={(n) => onNodeClick?.(n as unknown as GraphNode)}
          onEngineTick={() => followRef.current && fit()}
          onEngineStop={() => {
            if (followRef.current) fit();
            if (namesRef.current) namesRef.current.dataset.settled = "true";
          }}
          onRenderFramePost={afterFrame}
          nodeCanvasObject={(node, ctx) => {
            ctx.beginPath();
            ctx.arc(node.x ?? 0, node.y ?? 0, node.__size, 0, 2 * Math.PI);
            ctx.fillStyle = node.__color;
            ctx.fill();
          }}
        />
      );
      draw();
      sizes = new ResizeObserver(() => {
        draw();
        if (followRef.current) fit();
      });
      sizes.observe(container);
    });

    return () => {
      mounted = false;
      sizes?.disconnect();
      container.removeEventListener("pointerdown", takeView);
      container.removeEventListener("wheel", takeView);
      // Not while React is still rendering this component.
      const root = drawn;
      if (root) setTimeout(() => root.unmount(), 0);
    };
  }, [nodes, edges, highlightedIds, dark]); // eslint-disable-line

  return (
    <div className="relative w-full h-full">
      <div ref={containerRef} className="w-full h-full" />
      {/* Written for the eye. The same nodes are in the lists beside it. */}
      <div ref={namesRef} aria-hidden data-testid="graph-names" className="graph-names" />
    </div>
  );
}
