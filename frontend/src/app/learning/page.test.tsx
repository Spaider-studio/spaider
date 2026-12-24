import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ getAgents: vi.fn(), getConsolidationConfig: vi.fn(), getSleepReport: vi.fn(), runSleep: vi.fn() }));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useGraph } from "@/hooks/useGraph";
import { getConsolidationConfig, getSleepReport } from "@/lib/api";
import LearningPage from "./page";

const NEVER = "This knowledge base has not slept yet.";
const as = (...actions: string[]) =>
  useGraph.setState({ agentId: "kb-1", agents: [{ id: "kb-1", name: "Alpha", actions }] as never, agentsLoaded: true, agentsError: null });

beforeEach(() => {
  as("kb.read", "kb.manage");
  vi.mocked(getConsolidationConfig).mockResolvedValue({ interval_hours: 24, last_consolidated_at: null });
});

it("does not say that it never slept when the report could not be loaded", async () => {
  vi.mocked(getSleepReport).mockRejectedValueOnce(new Error("HTTP 500"));
  render(<LearningPage />);
  expect((await screen.findByRole("alert")).textContent).toContain("could not be loaded: HTTP 500");
  expect(screen.queryByText(NEVER)).toBeNull();

  vi.mocked(getSleepReport).mockResolvedValueOnce(null);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText(NEVER)).toBeTruthy();
});

it("names the steps, says when it sleeps, and leaves starting it to stewards", async () => {
  as("kb.read");
  vi.mocked(getSleepReport).mockResolvedValue({
    id: "r", status: "ok", started_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:00:01Z", passes: { fusion: { status: "ok", ms: 1, merged: 2 } },
  });
  render(<LearningPage />);

  expect(await screen.findByText("Duplicates")).toBeTruthy();
  expect(screen.getByText("2 merged")).toBeTruthy();
  expect(screen.getByText(/It sleeps every day/)).toBeTruthy();
  expect((screen.getByRole("button", { name: "Run sleep cycle now" }).closest("fieldset") as HTMLFieldSetElement).disabled).toBe(true);
  expect(screen.getByRole("note").textContent).toBe("Only stewards of this knowledge base can start it by hand.");
});
