import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ getMultiverseGraph: vi.fn(), listSwarmLinks: vi.fn().mockResolvedValue([]) }));
vi.mock("./MultiverseCanvas", () => ({ default: () => null }));
vi.mock("./SwarmDashboard", () => ({ default: () => null }));

import { getMultiverseGraph } from "@/lib/api";
import NeuralMultiverse from "./NeuralMultiverse";

const base = (id: string, node_count: number, edge_count: number) => ({ id, label: id, type: "agent_core", agent_id: id, properties: { node_count, edge_count } });

it("lists what each knowledge base holds, and says that only a part is drawn", async () => {
  vi.mocked(getMultiverseGraph).mockResolvedValue({
    nodes: [
      base("alpha", 65, 172), base("beta", 5125, 1000),
      { id: "a", label: "a", type: "FACT", agent_id: "alpha", properties: {} }, { id: "b", label: "b", type: "FACT", agent_id: "beta", properties: {} },
    ],
    edges: [{ id: "e", source: "a", target: "alpha", relation: "BELONGS_TO_AGENT" }],
    total_nodes: 5190,
  } as never);
  render(<NeuralMultiverse />);

  expect(await screen.findByText("65n · 172e")).toBeTruthy();
  expect(screen.getByText("5,125n · 1,000e")).toBeTruthy();
  expect(screen.getByText("5,190")).toBeTruthy();
  expect(screen.getByText(/^All knowledge bases · \d/).textContent).toContain("2 of 5,190 things · 0 of 1,172 connections");
});
