import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  synthesize: vi.fn(), downloadDataset: vi.fn(), exportChatML: vi.fn(), exportDpo: vi.fn(), generateAgenticDataset: vi.fn(), getAgents: vi.fn(), whoAmI: vi.fn(),
}));
vi.mock("@/components/shared/Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock("@/components/layout/Sidebar", () => ({ default: () => null }));
vi.mock("@/components/layout/Header", () => ({ default: () => null }));

import { useGraph } from "@/hooks/useGraph";
import { getAgents, synthesize, whoAmI } from "@/lib/api";
import SynthesizerPage from "./page";

it("sends what was chosen, and offers the path length only where it matters", async () => {
  vi.mocked(getAgents).mockResolvedValue([{ id: "kb-1", name: "Alpha" }, { id: "kb-2", name: "Beta", actions: ["kb.read"] }] as never);
  vi.mocked(synthesize).mockResolvedValue({ status: "completed", dataset_id: "20261223T100000Z", dataset_path: "x", stats: { total_samples: 3 } } as never);
  vi.mocked(whoAmI).mockResolvedValue({ org_actions: [] } as never);
  render(<SynthesizerPage />);
  await screen.findAllByRole("option", { name: "Alpha" });
  // A reader cannot generate one, and only an administrator can use all knowledge bases at once.
  expect((screen.getByRole("option", { name: "Beta (editors and stewards only)" }) as HTMLOptionElement).disabled).toBe(true);
  await waitFor(() => expect(whoAmI).toHaveBeenCalled());
  expect(screen.queryByRole("option", { name: /Multiverse/ })).toBeNull();
  expect(screen.queryByLabelText(/Min Path Length/)).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: /Reasoning Chains/ }));
  fireEvent.change(screen.getByLabelText(/^Knowledge base/), { target: { value: "kb-1" } });
  fireEvent.change(screen.getByLabelText("Output Format"), { target: { value: "sharegpt" } });
  fireEvent.change(screen.getByLabelText(/Min Path Length/), { target: { value: "3" } });
  fireEvent.click(screen.getByRole("button", { name: "Generate Dataset" }));

  await waitFor(() =>
    expect(synthesize).toHaveBeenCalledWith(
      expect.objectContaining({ agent_id: "kb-1", strategy: "reasoning_chains", output_format: "sharegpt", min_path_length: 3 })
    )
  );
  // The answer is shown, too.
  expect(await screen.findByText("Total Examples")).toBeTruthy();
  expect(screen.getByText(/^20261223/)).toBeTruthy();
});

it("does not offer to generate where nobody may", async () => {
  vi.mocked(getAgents).mockResolvedValue([{ id: "kb-1", name: "Alpha", actions: ["kb.read"] }] as never);
  useGraph.setState({ agents: [], agentsLoaded: false });
  render(<SynthesizerPage />);

  expect((await screen.findByRole("note")).textContent).toContain("Only editors and stewards");
  expect((screen.getByRole("button", { name: "Generate Dataset" }) as HTMLButtonElement).disabled).toBe(true);
});
