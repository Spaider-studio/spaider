import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  getAgents: vi.fn(),
  getGraph: vi.fn(),
  getGraphClusters: vi.fn(),
  getGraphStats: vi.fn(),
  getMultiverseGraph: vi.fn(),
}));

import { getAgents, getGraph, getGraphClusters, getGraphStats, getMultiverseGraph } from "@/lib/api";
import { useGraph } from "./useGraph";

const agents = [
  { id: "kb-1", name: "Alpha" },
  { id: "kb-2", name: "Beta" },
] as never;

beforeEach(() => {
  vi.mocked(getAgents).mockReset();
  vi.mocked(getGraph).mockReset();
  vi.mocked(getGraphClusters).mockReset();
  vi.mocked(getGraphStats).mockReset();
  vi.mocked(getMultiverseGraph).mockReset();
  useGraph.setState({ agentId: null, agents: [], agentsError: null, agentsLoaded: false, nodes: [], stats: null });
});

describe("choosing a knowledge base", () => {
  it("only records the choice, so pages without a graph do not load one", () => {
    // Every pick in the header used to fetch the graph, the clusters and the
    // statistics, on every page, whether or not the page shows a graph.
    useGraph.getState().setAgentId("kb-2");

    expect(useGraph.getState().agentId).toBe("kb-2");
    expect(getGraph).not.toHaveBeenCalled();
    expect(getMultiverseGraph).not.toHaveBeenCalled();
    expect(getGraphStats).not.toHaveBeenCalled();
    expect(getGraphClusters).not.toHaveBeenCalled();
  });

  it("drops the previous knowledge base's graph so it is never shown for the new one", () => {
    useGraph.setState({ agentId: "kb-1", nodes: [{ id: "n1" } as never], stats: {} as never });

    useGraph.getState().setAgentId("kb-2");

    expect(useGraph.getState().nodes).toEqual([]);
    expect(useGraph.getState().stats).toBeNull();
  });
});

describe("the list of knowledge bases", () => {
  it("is fetched once however many components ask for it", async () => {
    vi.mocked(getAgents).mockResolvedValue(agents);

    await Promise.all([useGraph.getState().loadAgents(), useGraph.getState().loadAgents(), useGraph.getState().loadAgents()]);

    expect(getAgents).toHaveBeenCalledTimes(1);
    expect(useGraph.getState().agents).toEqual(agents);
  });

  it("is not fetched again once it is there", async () => {
    vi.mocked(getAgents).mockResolvedValue(agents);
    await useGraph.getState().loadAgents();

    await useGraph.getState().loadAgents();

    expect(getAgents).toHaveBeenCalledTimes(1);
  });

  it("keeps the error, and can be tried again", async () => {
    vi.mocked(getAgents).mockRejectedValueOnce(new Error("API rate limit exceeded")).mockResolvedValueOnce(agents);

    await useGraph.getState().loadAgents();
    expect(useGraph.getState().agentsError).toBe("API rate limit exceeded");
    expect(useGraph.getState().agents).toEqual([]);

    await useGraph.getState().loadAgents(true);

    expect(useGraph.getState().agentsError).toBeNull();
    expect(useGraph.getState().agents).toEqual(agents);
  });

  it("forgets a choice that no longer exists", async () => {
    useGraph.setState({ agentId: "deleted-kb" });
    vi.mocked(getAgents).mockResolvedValue(agents);

    await useGraph.getState().loadAgents();

    expect(useGraph.getState().agentId).toBeNull();
  });
});

describe("the graph", () => {
  it("drops an edge to a node that was not sent, which would crash the canvas", async () => {
    const node = (id: string) => ({ id, label: id, type: "CONCEPT" });
    vi.mocked(getMultiverseGraph).mockResolvedValue({
      nodes: [node("a"), node("b")],
      edges: [{ id: "ok", source: "a", target: "b" }, { id: "gone", source: "retired", target: "a" }],
    } as never);

    await useGraph.getState().fetchAll();

    expect(useGraph.getState().nodes).toHaveLength(2);
    expect(useGraph.getState().edges.map((edge) => edge.id)).toEqual(["ok"]);
  });

  it("says that it is a part, if the server has more than it sent", async () => {
    useGraph.setState({ agentId: "kb-1" });
    vi.mocked(getGraphClusters).mockResolvedValue({ total_nodes: 5000, clusters: [], cluster_edges: [] } as never);
    vi.mocked(getGraph).mockResolvedValue({ nodes: [{ id: "a", label: "a", type: "FACT" }], edges: [], node_count: 1, total_nodes: 5000 } as never);

    await useGraph.getState().fetchAll();

    expect(useGraph.getState()).toMatchObject({ isTruncated: true, serverNodeCount: 5000 });
  });

  it("does not count the dots of knowledge bases as missing knowledge", async () => {
    vi.mocked(getMultiverseGraph).mockResolvedValue({
      nodes: [{ id: "a", label: "a", type: "FACT" }, { id: "kb-1", label: "Alpha", type: "agent_core" }], edges: [], node_count: 2, total_nodes: 1,
    } as never);

    await useGraph.getState().fetchAll();

    expect(useGraph.getState().isTruncated).toBe(false);
  });

  it("does not drop knowledge to make room for the dots of knowledge bases", async () => {
    const facts = Array.from({ length: 2000 }, (_, i) => ({ id: `f${i}`, label: "f", type: "FACT", agent_id: "kb-0" }));
    const bases = Array.from({ length: 23 }, (_, i) => ({ id: `kb-${i}`, label: "kb", type: "agent_core" }));
    const edges = facts.map((fact) => ({ id: `${fact.id}-e`, source: fact.id, target: "kb-0", relation: "BELONGS_TO_AGENT" }));
    vi.mocked(getMultiverseGraph).mockResolvedValue({ nodes: [...facts, ...bases], edges, node_count: 2023, total_nodes: 5190 } as never);

    await useGraph.getState().fetchAll();

    expect(useGraph.getState().nodes).toHaveLength(2023);
    expect(useGraph.getState().edges).toHaveLength(2000);
    expect(useGraph.getState()).toMatchObject({ isTruncated: true, serverNodeCount: 5190 });
  });

  it("keeps the graph of the knowledge base that was chosen last, however slow the first one is", async () => {
    let first: (value: unknown) => void = () => {};
    vi.mocked(getGraphClusters).mockResolvedValue(null as never);
    vi.mocked(getGraph).mockImplementation((id) =>
      id === "kb-1" ? (new Promise((resolve) => (first = resolve)) as never) : Promise.resolve({ nodes: [{ id: "beta", label: "b", type: "FACT" }], edges: [] } as never)
    );
    useGraph.getState().setAgentId("kb-1");
    const slow = useGraph.getState().fetchAll();
    useGraph.getState().setAgentId("kb-2");
    await useGraph.getState().fetchAll();
    first({ nodes: [{ id: "alpha", label: "a", type: "FACT" }], edges: [] });
    await slow;

    expect(useGraph.getState().nodes.map((node) => node.id)).toEqual(["beta"]);
    expect(useGraph.getState().isLoading).toBe(false);
  });
});
