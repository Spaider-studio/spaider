import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ getAgents: vi.fn(), getUsage: vi.fn(), whoAmI: vi.fn() }));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useGraph } from "@/hooks/useGraph";
import { getAgents, getUsage } from "@/lib/api";
import UsagePage from "./page";

function as(...actions: string[]) {
  const agents = [{ id: "kb-1", name: "Alpha", actions }];
  vi.mocked(getAgents).mockResolvedValue(agents as never);
  useGraph.setState({ agentId: "kb-1", agents: agents as never, agentsLoaded: true, agentsError: null });
}

const days = [{ day: "2026-12-23", written: 1, asked: 0 }, { day: "2026-12-24", written: 2, asked: 7 }];
const people = [
  { id: "a", name: "claude-code", written: 3, asked: 5, last_day: "2026-12-24" },
  { id: null, written: 0, asked: 2, last_day: "2026-12-23" },
];

beforeEach(() => {
  vi.clearAllMocks();
  as("kb.read", "kb.audit");
});

describe("Usage", () => {
  it("shows both counts, who it was, and every day as a table", async () => {
    vi.mocked(getUsage).mockResolvedValue({ complete: true, days, people });
    render(<UsagePage />);

    expect(await screen.findByRole("img", { name: "Written: 3 in 2 days, at most 2 on one day" })).toBeTruthy();
    expect(screen.getByRole("img", { name: "Asked: 7 in 2 days, at most 7 on one day" })).toBeTruthy();
    expect(screen.getByText("claude-code")).toBeTruthy();
    expect(screen.getByText("Not recorded")).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByText("Every day as a table")).toBeTruthy();
  });

  it("asks for another span", async () => {
    vi.mocked(getUsage).mockResolvedValue({ complete: true, days, people });
    render(<UsagePage />);

    fireEvent.change(await screen.findByLabelText("Time"), { target: { value: "90" } });
    await waitFor(() => expect(getUsage).toHaveBeenLastCalledWith("kb-1", 90));
  });

  it("says that a part is missing, and that nobody was there", async () => {
    vi.mocked(getUsage).mockResolvedValue({ complete: false, days, people: [] });
    render(<UsagePage />);

    expect((await screen.findByRole("status")).textContent).toContain("too low");
    expect(screen.getByText(/^Nobody has used this/)).toBeTruthy();
  });

  it("does not ask for what will be refused", async () => {
    as("kb.read");
    render(<UsagePage />);

    expect(await screen.findByText(/^Only stewards and auditors/)).toBeTruthy();
    expect(getUsage).not.toHaveBeenCalled();
  });
});
