import { NODE_TYPE_COLORS, NODE_TYPE_LABELS } from "./constants";
import type { GraphNode } from "./types";

export function cn(...classes: (string | undefined | null | false)[]): string {
  return classes.filter(Boolean).join(" ");
}

export function getNodeColor(type: string): string {
  return NODE_TYPE_COLORS[type.toUpperCase()] ?? NODE_TYPE_COLORS.OTHER;
}

const AGENT_COLORS = [
  "#8B5CF6", "#EC4899", "#06B6D4", "#10B981", "#F59E0B", "#EF4444", "#3B82F6", "#84CC16", "#F97316", "#A78BFA",
];

/** The same color for a knowledge base wherever it appears. */
export function agentColor(agentId: string | undefined | null): string {
  if (!agentId) return NODE_TYPE_COLORS.OTHER;
  let hash = 0;
  for (let i = 0; i < agentId.length; i++) hash = (Math.imul(31, hash) + agentId.charCodeAt(i)) | 0;
  return AGENT_COLORS[Math.abs(hash) % AGENT_COLORS.length];
}

/** A cluster stands for nodes of one type, and is drawn like them. */
export function drawnType(node: Pick<GraphNode, "type" | "properties">): string {
  if (node.type !== "CLUSTER") return node.type;
  return (node.properties as { original_type?: string } | undefined)?.original_type ?? "OTHER";
}

/** The color of a node, the same in every view of the graph. */
export function graphColor(node: Pick<GraphNode, "type" | "properties" | "agent_id">): string {
  return (node.type as string) === "agent_core" ? agentColor(node.agent_id) : getNodeColor(drawnType(node));
}

export function formatDate(date: string | Date | undefined): string {
  if (!date) return "—";
  const d = typeof date === "string" ? new Date(date) : date;
  return d.toLocaleDateString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** "3 h ago". For anything older than a week, the date. */
export function formatAge(date: string, now: number = Date.now()): string {
  const seconds = (now - new Date(date).getTime()) / 1000;
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)} h ago`;
  if (seconds < 7 * 86_400) return `${Math.floor(seconds / 86_400)} d ago`;
  return formatDate(date);
}

export function truncate(str: string, maxLen: number): string {
  if (str.length <= maxLen) return str;
  return str.slice(0, maxLen - 3) + "...";
}

/** "5,000". The Studio speaks English, whatever the machine is set to. */
export function formatCount(count: number): string {
  return count.toLocaleString("en-US");
}

export function formatNodeType(type: string): string {
  const upper = type.toUpperCase();
  return NODE_TYPE_LABELS[upper] ?? type.charAt(0) + type.slice(1).toLowerCase().replace(/_/g, " ");
}

export function formatNumber(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

export function downloadBlob(
  content: string | Blob,
  filename: string,
  mimeType = "application/jsonl"
) {
  const blob =
    content instanceof Blob
      ? content
      : new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export function maskApiKey(key: string): string {
  if (key.length <= 8) return "••••••••";
  return key.slice(0, 4) + "••••••••" + key.slice(-4);
}

export function hexToRgba(hex: string, alpha: number): string {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}
