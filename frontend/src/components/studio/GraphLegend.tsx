import type { GraphNode } from "@/lib/types";
import { NODE_TYPE_COLORS, NODE_TYPE_LABELS } from "@/lib/constants";
import { isKnowledgeBase } from "@/lib/graphCounts";
import { drawnType } from "@/lib/utils";

/** What the colors in the graph mean: those that occur, the most frequent first. And how to move in it. */
export default function GraphLegend({ nodes, is3D }: { nodes: GraphNode[]; is3D: boolean }) {
  const counts = new Map<string, number>();
  for (const node of nodes) {
    if (isKnowledgeBase(node)) continue;
    const type = drawnType(node).toUpperCase();
    const known = type in NODE_TYPE_COLORS ? type : "OTHER";
    counts.set(known, (counts.get(known) ?? 0) + 1);
  }
  const types = [...counts].sort(([a, m], [b, n]) => Number(a === "OTHER") - Number(b === "OTHER") || n - m || a.localeCompare(b));
  if (types.length === 0) return null;
  return (
    <div className="absolute bottom-0 left-[285px] right-0 z-[5] px-4 pb-2 text-xs text-zinc-300 pointer-events-none select-none">
      <ul aria-label="Colors of the nodes" className="flex flex-wrap gap-x-4 gap-y-1">
        {types.map(([type]) => (
          <li key={type} className="flex items-center gap-1.5 whitespace-nowrap">
            <span className="w-2 h-2 rounded-full" style={{ background: NODE_TYPE_COLORS[type] }} />
            {NODE_TYPE_LABELS[type] ?? type}
          </li>
        ))}
      </ul>
      <p className="mt-1 text-[11px] text-zinc-400">
        {is3D ? "Drag to turn, scroll to zoom, drag with the right button to move." : "Drag to move, scroll to zoom."}
      </p>
    </div>
  );
}
