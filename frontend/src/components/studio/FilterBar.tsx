"use client";

import { SlidersHorizontal, X } from "lucide-react";
import { isKnowledgeBase } from "@/lib/graphCounts";
import type { GraphNode } from "@/lib/types";
import { getNodeColor } from "@/lib/utils";

/** What to leave out. New types that appear in the data are shown until someone hides them. */
export interface Filters {
  hiddenTypes: Set<string>;
  search: string;
}

export const NO_FILTERS: Filters = { hiddenTypes: new Set(), search: "" };

export const isFiltering = (filters: Filters) => filters.hiddenTypes.size > 0 || filters.search.trim() !== "";

export function applyFilters(nodes: GraphNode[], filters: Filters): GraphNode[] {
  if (!isFiltering(filters)) return nodes;
  const wanted = filters.search.trim().toLowerCase();
  return nodes.filter(
    (node) => !filters.hiddenTypes.has(node.type) && (!wanted || node.label.toLowerCase().includes(wanted))
  );
}

/** The types to choose from are those in the data, not a list that has to be kept up to date. */
export function typesOf(nodes: GraphNode[]): string[] {
  return [...new Set(nodes.filter((node) => !isKnowledgeBase(node)).map((node) => node.type as string))].sort();
}

export default function FilterBar({
  types,
  filters,
  onChange,
}: {
  types: string[];
  filters: Filters;
  onChange: (filters: Filters) => void;
}) {
  function toggleType(type: string) {
    const hiddenTypes = new Set(filters.hiddenTypes);
    if (!hiddenTypes.delete(type)) hiddenTypes.add(type);
    onChange({ ...filters, hiddenTypes });
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-semibold text-gray-400 uppercase tracking-wider flex items-center gap-1.5">
          <SlidersHorizontal className="w-3 h-3" />
          Find and filter
        </h3>
        {isFiltering(filters) && (
          <button
            onClick={() => onChange(NO_FILTERS)}
            className="text-xs text-gray-400 hover:text-gray-300 flex items-center gap-1 transition-colors"
          >
            <X className="w-3 h-3" />
            Reset
          </button>
        )}
      </div>

      <input
        aria-label="Find by name"
        className="w-full bg-[#12121A] border border-[#2A2A35] rounded-lg px-3 py-1.5 text-xs text-gray-200 placeholder-gray-600 focus:outline-none focus:border-accent-blue transition-colors"
        placeholder="Find by name"
        value={filters.search}
        onChange={(e) => onChange({ ...filters, search: e.target.value })}
      />

      <div className="flex flex-wrap gap-1.5">
        {types.map((type) => {
          const color = getNodeColor(type);
          const active = !filters.hiddenTypes.has(type);
          return (
            <button
              key={type}
              aria-pressed={active}
              onClick={() => toggleType(type)}
              className="flex items-center gap-1 px-2 py-0.5 rounded-full text-xs transition-all"
              style={{
                backgroundColor: active ? `${color}22` : "transparent",
                color: active ? color : "#8B93A3",
                // Some types are grey when they are shown, too.
                textDecoration: active ? undefined : "line-through",
                border: `1px solid ${active ? `${color}44` : "#2A2A35"}`,
              }}
            >
              <span className="w-1.5 h-1.5 rounded-full" style={{ background: active ? color : "#52525b" }} />
              {type}
            </button>
          );
        })}
      </div>
    </div>
  );
}
