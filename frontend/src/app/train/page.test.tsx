import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  createModelVersion: vi.fn(), getAgents: vi.fn(), listFineTuneProviders: vi.fn(), listModelVersions: vi.fn(), promoteModelVersion: vi.fn(),
  refreshModelVersion: vi.fn(), rollbackModel: vi.fn(), cancelModelVersion: vi.fn(), evaluateModelVersion: vi.fn(),
}));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useGraph } from "@/hooks/useGraph";
import { cancelModelVersion, evaluateModelVersion, listFineTuneProviders, listModelVersions, rollbackModel } from "@/lib/api";
import { readItems } from "./Evaluate";
import TrainPage from "./page";

const version = (status: string) => ({ id: "v1", provider: "openai", base_model: "gpt", fine_tuned_model: "ft:gpt:acme", status, created_at: "" });

beforeEach(() => {
  useGraph.setState({ agentId: "kb-1", agents: [{ id: "kb-1", name: "Alpha", actions: ["kb.manage"] }] as never, agentsLoaded: true, agentsError: null });
  vi.mocked(listFineTuneProviders).mockResolvedValue([]);
  vi.mocked(rollbackModel).mockResolvedValue({} as never);
});

it("says which model answers, and asks before it goes back to the default", async () => {
  vi.mocked(listModelVersions).mockResolvedValue([version("active")]);
  render(<TrainPage />);
  expect(await screen.findByText(/your trained model ft:gpt:acme/)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Go back to the default model" }));
  expect((await screen.findByRole("dialog")).textContent).toContain("You can promote ft:gpt:acme again at any time.");
  expect(rollbackModel).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Go back" }));
  await waitFor(() => expect(rollbackModel).toHaveBeenCalledWith("kb-1"));
});

it("offers a retired model again, and no way back when the default answers", async () => {
  vi.mocked(listModelVersions).mockResolvedValue([version("retired")]);
  render(<TrainPage />);

  expect(await screen.findByText("the default model of this server")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Promote again" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Go back to the default model" })).toBeNull();
});

it("does not name a model when the list could not be loaded", async () => {
  vi.mocked(listModelVersions).mockRejectedValue(new Error("HTTP 500"));
  render(<TrainPage />);

  expect((await screen.findByRole("alert")).textContent).toBe("HTTP 500");
  expect(screen.queryByText(/Questions are answered by/)).toBeNull();
});

it("asks before a training is cancelled", async () => {
  vi.mocked(listModelVersions).mockResolvedValue([version("training")]);
  vi.mocked(cancelModelVersion).mockResolvedValue({} as never);
  render(<TrainPage />);

  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  expect(cancelModelVersion).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: "Cancel training" }));
  await waitFor(() => expect(cancelModelVersion).toHaveBeenCalledWith("v1"));
});

it("compares on enough questions, and says what came out", async () => {
  vi.mocked(listModelVersions).mockResolvedValue([version("trained")]);
  vi.mocked(evaluateModelVersion).mockResolvedValue({} as never);
  render(<TrainPage />);

  const box = await screen.findByLabelText("Questions and answers");
  const compare = screen.getByRole("button", { name: "Compare" }) as HTMLButtonElement;
  fireEvent.change(box, { target: { value: "Where is the shop? | Fly.io\nno answer" } });
  expect(screen.getByText('Line 2 is not "question | answer".')).toBeTruthy();
  fireEvent.change(box, { target: { value: "Q? | A\n".repeat(19) } });
  expect(screen.getByText("19 of at least 20")).toBeTruthy();
  expect(compare.disabled).toBe(true);
  fireEvent.change(box, { target: { value: "Q? | A\n".repeat(20) } });

  const lost = { passed: false, items: 20, base_score: 0.61, candidate_score: 0.6, mean_delta: -0.01, confidence: 0.4 };
  vi.mocked(listModelVersions).mockResolvedValue([{ ...version("evaluated"), eval_result: JSON.stringify(lost) }]);
  fireEvent.click(compare);
  expect(await screen.findByText(/not measurably better/)).toBeTruthy();
  expect(vi.mocked(evaluateModelVersion).mock.calls[0][1]).toHaveLength(20);
  expect(screen.getByText("61 %")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Promote" }) as HTMLButtonElement).disabled).toBe(true);
});

it("reads the file that the command line takes", () => {
  expect(readItems('[{"question": "A | B?", "expected": "C", "note": 1}]')).toEqual([{ question: "A | B?", expected: "C" }]);
  expect(() => readItems('[{"question": "A"}]')).toThrow("expected");
});
