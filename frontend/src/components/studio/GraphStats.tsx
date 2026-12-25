"use client";

import { useGraph } from "@/hooks/useGraph";
import { NODE_TYPE_COLORS } from "@/lib/constants";
import { countKnowledge, isKnowledgeBase, totalKnowledge } from "@/lib/graphCounts";
import { formatNumber } from "@/lib/utils";

export default function GraphStats() {
  const { nodes, edges, stats, isTruncated } = useGraph();

  // The server counts all of it. What is loaded may be a part.
  const counted = totalKnowledge(nodes) ?? countKnowledge(nodes, edges);
  const nodeCount = stats?.node_count ?? counted.nodes;
  const edgeCount = stats?.edge_count ?? counted.edges;
  const typeCounts =
    stats?.type_distribution ??
    nodes.filter((node) => !isKnowledgeBase(node)).reduce<Record<string, number>>((acc, n) => {
      acc[n.type] = (acc[n.type] ?? 0) + 1;
      return acc;
    }, {});

  const topTypes = Object.entries(typeCounts)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 5);

  const maxCount = topTypes[0]?.[1] ?? 1;

  return (
    <div className="flex flex-col gap-3">
      <h3 className="text-xs font-semibold text-quiet">
        In numbers
      </h3>

      <div className="grid grid-cols-2 gap-2">
        <div className="bg-card border border-line rounded-lg p-3 text-center">
          <div className="text-2xl font-bold text-main">{formatNumber(nodeCount)}</div>
          <div className="text-xs text-quiet mt-0.5">Things</div>
        </div>
        <div className="bg-card border border-line rounded-lg p-3 text-center">
          <div className="text-2xl font-bold text-yes">{formatNumber(edgeCount)}</div>
          <div className="text-xs text-quiet mt-0.5">Connections</div>
        </div>
      </div>

      {isTruncated && !stats && topTypes.length > 0 && (
        <p className="text-xs text-quiet">Types of the things that are loaded:</p>
      )}
      {topTypes.length > 0 && (
        <div className="flex flex-col gap-1.5">
          {topTypes.map(([type, count]) => {
            const color = NODE_TYPE_COLORS[type] ?? NODE_TYPE_COLORS.OTHER;
            const pct = (count / maxCount) * 100;
            return (
              <div key={type} className="flex items-center gap-2">
                <span className="text-xs text-quiet w-20 truncate">{type}</span>
                <div className="flex-1 bg-ground rounded-full h-1.5 overflow-hidden">
                  <div
                    className="h-full rounded-full transition-all duration-500"
                    style={{ width: `${pct}%`, backgroundColor: color }}
                  />
                </div>
                <span className="text-xs text-quiet min-w-6 text-right">{formatNumber(count)}</span>
              </div>
            );
          })}
        </div>
      )}

      {stats && (
        <div className="text-xs text-quiet text-right">
          density: {(stats.density * 100).toFixed(3)}%
        </div>
      )}
    </div>
  );
}
