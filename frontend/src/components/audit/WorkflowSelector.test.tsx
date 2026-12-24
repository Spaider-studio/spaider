import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  getAgents: vi.fn(async () => [
    { id: "kb-1", name: "Alpha" },
    { id: "kb-2", name: "Beta" },
  ]),
  getGraph: vi.fn(),
  getGraphClusters: vi.fn(),
  getGraphStats: vi.fn(),
  getMultiverseGraph: vi.fn(),
}));

import { useGraph } from "@/hooks/useGraph";
import type { WorkflowRun } from "@/lib/types";
import WorkflowSelector from "./WorkflowSelector";

function run(id: string, kb: string): WorkflowRun {
  return { id, workflow_id: id, agent_id: kb, started_at: "2026-01-01T00:00:00Z", event_count: 3 };
}

const props = { selectedRun: null, loading: false, onSelectRun: vi.fn() };

beforeEach(() => {
  vi.clearAllMocks();
  useGraph.setState({
    agents: [
      { id: "kb-1", name: "Alpha" },
      { id: "kb-2", name: "Beta" },
    ] as never,
  });
});

describe("WorkflowSelector", () => {
  it("has no knowledge base picker of its own: the header's choice applies", () => {
    // The audit page used to have a second picker with a different meaning next to the header's.
    const { container } = render(<WorkflowSelector {...props} runs={[]} />);

    expect(container.querySelector("select")).toBeNull();
  });

  it("names the knowledge base of each run, not the start of its id", () => {
    render(<WorkflowSelector {...props} runs={[run("run-a", "kb-1"), run("run-b", "kb-2")]} />);

    expect(screen.getByText("Alpha")).toBeTruthy();
    expect(screen.getByText("Beta")).toBeTruthy();
  });

  it("falls back to the start of the id for a knowledge base it does not know", () => {
    render(<WorkflowSelector {...props} runs={[run("run-a", "d5f139aa-a873-4b29")]} />);

    expect(screen.getByText("d5f139aa")).toBeTruthy();
  });

  it("filters the list by what is typed", () => {
    const runs = [{ ...run("1", "kb-1"), last_type: "node_deleted" }, { ...run("2", "kb-2"), last_type: "review_accepted" }];
    render(<WorkflowSelector {...props} runs={runs} />);

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "approved" } });

    expect(screen.queryByText("Entry deleted")).toBeNull();
    expect(screen.getByText("Statement approved")).toBeTruthy();
  });

  it("says what happened, not an id", () => {
    const runs = [
      { ...run("6f0b1f5e-1", "kb-1"), last_type: "ingest_completed", source: "cursor", by_name: "mcp-cursor" },
      { ...run("6f0b1f5e-2", "kb-1"), last_type: "something_new" },
    ];
    const { container } = render(<WorkflowSelector {...props} runs={runs} />);

    expect(screen.getByText("Knowledge stored · cursor")).toBeTruthy();
    expect(screen.getByText("mcp-cursor · Alpha")).toBeTruthy();
    expect(screen.getByText("Something new")).toBeTruthy();
    expect(container.textContent).not.toContain("6f0b1f5e");
  });

  it("offers older entries only if there are any", () => {
    const more = vi.fn();
    const { rerender } = render(<WorkflowSelector {...props} runs={[run("a", "kb-1")]} onMore={more} />);
    fireEvent.click(screen.getByRole("button", { name: "Load older entries" }));
    expect(more).toHaveBeenCalled();

    rerender(<WorkflowSelector {...props} runs={[run("a", "kb-1")]} />);
    expect(screen.queryByRole("button", { name: "Load older entries" })).toBeNull();
  });

  it("says there are no runs yet only when that is true", () => {
    render(<WorkflowSelector {...props} runs={[]} />);

    expect(screen.getByText(/Nothing happened yet/)).toBeTruthy();
  });

  it("does not claim there are no runs when loading them failed", () => {
    render(<WorkflowSelector {...props} runs={[]} failed />);

    expect(screen.queryByText(/Nothing happened yet/)).toBeNull();
    expect(screen.getByText(/could not be loaded/)).toBeTruthy();
  });
});
