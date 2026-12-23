import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  synthesize: vi.fn(), downloadDataset: vi.fn(), exportChatML: vi.fn(), exportDpo: vi.fn(), generateAgenticDataset: vi.fn(), getAgents: vi.fn(),
}));
vi.mock("@/components/shared/Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock("@/components/layout/Sidebar", () => ({ default: () => null }));
vi.mock("@/components/layout/Header", () => ({ default: () => null }));

import { getAgents, synthesize } from "@/lib/api";
import SynthesizerPage from "./page";

it("sends what was chosen, and offers the path length only where it matters", async () => {
  vi.mocked(getAgents).mockResolvedValue([{ id: "kb-1", name: "Alpha" }] as never);
  vi.mocked(synthesize).mockResolvedValue({ status: "completed", dataset_id: "20261223T100000Z", dataset_path: "x", stats: { total_samples: 3 } } as never);
  render(<SynthesizerPage />);
  await screen.findAllByRole("option", { name: "Alpha" });
  expect(screen.queryByLabelText(/Min Path Length/)).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: /Reasoning Chains/ }));
  fireEvent.change(screen.getByLabelText(/^Agent/), { target: { value: "kb-1" } });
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
