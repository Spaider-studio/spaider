import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ getAgents: vi.fn(), getGraph: vi.fn(), getGraphClusters: vi.fn(), getGraphStats: vi.fn(), getMultiverseGraph: vi.fn(), whoAmI: vi.fn() }));
vi.mock("@/components/studio/GraphCanvas3D", () => ({ default: ({ nodes }: { nodes: unknown[] }) => <p>canvas with {nodes.length}</p> }));
vi.mock("@/components/studio/GraphCanvas2D", () => ({ default: () => null }));
vi.mock("@/components/studio/IngestPanel", () => ({ default: () => null }));
vi.mock("@/components/studio/QueryPanel", () => ({ default: () => null }));
vi.mock("@/components/studio/SwarmDashboard", () => ({ default: () => <p>asks everywhere</p> }));
vi.mock("@/components/studio/LivePheromoneStream", () => ({ default: () => null }));
vi.mock("@/components/studio/NodeDetailPanel", () => ({ default: () => null }));
vi.mock("@/components/layout/Sidebar", () => ({ default: () => null }));
vi.mock("@/components/layout/CommandPaletteHost", () => ({ default: () => null }));

import { useGraph } from "@/hooks/useGraph";
import { useMe } from "@/hooks/useAccess";
import { getAgents, getGraph, getGraphClusters, getGraphStats, getMultiverseGraph, whoAmI } from "@/lib/api";
import StudioPage from "./page";

const facts = Array.from({ length: 4 }, (_, i) => ({ id: `f${i}`, label: `fact ${i}`, type: "FACT", properties: {} }));

beforeEach(() => {
  useMe.getState().forget();
  vi.mocked(getMultiverseGraph).mockClear();
  vi.mocked(whoAmI).mockResolvedValue({ org_actions: ["org.admin"] } as never);
  vi.mocked(getAgents).mockResolvedValue([{ id: "kb-1", name: "Alpha" }] as never);
  vi.mocked(getGraph).mockResolvedValue({ nodes: facts, edges: [], total_nodes: 5000 } as never);
  vi.mocked(getGraphStats).mockResolvedValue({ node_count: 5000, edge_count: 9, type_distribution: { FACT: 5000 }, density: 0 } as never);
  vi.mocked(getGraphClusters).mockResolvedValue({
    total_nodes: 5000, clusters: [{ id: "c1", label: "FACT", type: "FACT", node_count: 5000, sample_node_ids: [] }], cluster_edges: [],
  } as never);
  vi.mocked(getMultiverseGraph).mockResolvedValue({
    nodes: [...facts, { id: "kb-1", label: "Alpha", type: "agent_core", properties: { node_count: 5000, edge_count: 9 } }], edges: [], total_nodes: 5000,
  } as never);
  useGraph.setState({ agentId: "kb-1", agents: [], agentsLoaded: false, nodes: [], edges: [], viewMode: "auto" });
});

it("speaks of a part only where a part is shown", async () => {
  render(<StudioPage />);
  // Large, so it opens with the clusters, and they cover everything.
  await screen.findByText("canvas with 1");
  expect(screen.queryByText(/are loaded/)).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Full" }));

  expect(await screen.findByText("canvas with 4")).toBeTruthy();
  expect(screen.getByText(/^4 of 5,000 things are loaded\./).textContent).toContain("The cluster view covers all of them.");
  fireEvent.change(screen.getByLabelText("Find by name"), { target: { value: "fact 2" } });
  expect(screen.getByText(/^4 of 5,000 things are loaded\./).textContent).toContain("Search and filters cover only those.");
});

it("does not recommend the cluster view for all knowledge bases together", async () => {
  render(<StudioPage />);
  await screen.findByText("canvas with 1");
  await act(async () => useGraph.getState().setAgentId(null));

  expect((await screen.findByText(/^4 of 5,000 things are loaded\./)).textContent).toContain("Choose a knowledge base to see more of it.");
  expect(screen.queryByRole("button", { name: "Cluster" })).toBeNull();
});

it("starts with the first knowledge base for someone who may not see all of them", async () => {
  vi.mocked(whoAmI).mockResolvedValue({ org_actions: ["org.create_kb"] } as never);
  useGraph.setState({ agentId: null });
  render(<StudioPage />);

  await screen.findByText("canvas with 1");

  expect(useGraph.getState().agentId).toBe("kb-1");
  // They used to land on a refusal.
  expect(getMultiverseGraph).not.toHaveBeenCalled();
  expect(screen.queryByText(/^All knowledge bases/)).toBeNull();
});

it("lets someone who is no administrator ask all knowledge bases they can open", async () => {
  vi.mocked(whoAmI).mockResolvedValue({ org_actions: [] } as never);
  vi.mocked(getAgents).mockResolvedValue([{ id: "kb-1", name: "Alpha" }, { id: "kb-2", name: "Beta" }] as never);
  render(<StudioPage />);

  fireEvent.click(await screen.findByRole("button", { name: "All I can open" }));
  expect(screen.getByText("asks everywhere")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "This one" }));
  expect(screen.queryByText("asks everywhere")).toBeNull();
});
