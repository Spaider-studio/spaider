import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  createModelVersion: vi.fn(), getAgents: vi.fn(), listFineTuneProviders: vi.fn(), listModelVersions: vi.fn(), promoteModelVersion: vi.fn(),
  refreshModelVersion: vi.fn(), rollbackModel: vi.fn(),
}));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useGraph } from "@/hooks/useGraph";
import { listFineTuneProviders, listModelVersions, rollbackModel } from "@/lib/api";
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
