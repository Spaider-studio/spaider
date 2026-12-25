import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const replace = vi.fn();
const router = { replace };
vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("@/lib/api", () => ({
  countReviews: vi.fn(), getAgents: vi.fn(), getGraphStats: vi.fn(), getReviewMode: vi.fn(), listMembers: vi.fn(), listReviews: vi.fn(), setReviewMode: vi.fn(),
}));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useGraph } from "@/hooks/useGraph";
import { countReviews, getAgents, getGraphStats, getReviewMode, listMembers, listReviews, setReviewMode } from "@/lib/api";
import HomePage from "../page";
import StartPage from "./page";

function world({ nodes = 0, open = 0, decided = 0, mode = "contributors", clients = [] as string[] }) {
  vi.mocked(getGraphStats).mockResolvedValue({ node_count: nodes } as never);
  vi.mocked(listReviews).mockImplementation(async (_kb, list) => ({ reviews: Array(list === "open" ? open : decided).fill({}) }) as never);
  vi.mocked(getReviewMode).mockResolvedValue({ mode, may_change: true } as never);
  vi.mocked(listMembers).mockResolvedValue(clients.map((name) => ({ id: name, name, kind: "service_account", role: "contributor" })));
}
const as = (...actions: string[]) => {
  vi.mocked(getAgents).mockResolvedValue([{ id: "kb-1", name: "Alpha", actions }] as never);
  useGraph.setState({ agentId: "kb-1", agents: [], agentsLoaded: false, agentsError: null });
};
const done = () => screen.queryAllByLabelText("Done").length;

beforeEach(() => {
  replace.mockReset();
  vi.mocked(countReviews).mockResolvedValue({ waiting: 0, knowledge_bases: [] });
  as("kb.read", "kb.manage");
});
afterEach(() => vi.useRealTimers());

it("follows along while an agent writes and a person decides", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  world({ clients: ["mcp-claude-code"] });
  render(<StartPage />);
  expect(await screen.findByText("Has a key: Claude Code.")).toBeTruthy();
  expect(screen.getByText("Nothing has arrived yet.")).toBeTruthy();
  expect(done()).toBe(1);

  world({ clients: ["mcp-claude-code"], open: 1 });
  await act(async () => vi.advanceTimersByTimeAsync(4_000));
  expect(screen.getByRole("link", { name: "One statement waits for you" }).getAttribute("href")).toBe("/reviews");
  expect(done()).toBe(2);

  world({ clients: ["mcp-claude-code"], decided: 1, nodes: 3 });
  await act(async () => vi.advanceTimersByTimeAsync(4_000));
  expect(done()).toBe(3);
});

it("offers to approve first where everything counts at once", async () => {
  world({ mode: "off" });
  vi.mocked(setReviewMode).mockImplementation(async () => {
    world({ mode: "contributors" });
    return { mode: "contributors" } as never;
  });
  render(<StartPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Let me approve it first" }));
  expect(await screen.findByText(/What an agent writes waits for you/)).toBeTruthy();
  expect(setReviewMode).toHaveBeenCalledWith("kb-1", "contributors");
});

it("does not ask for the list of members on behalf of someone who may not see it", async () => {
  as("kb.read");
  world({ mode: "off" });
  vi.mocked(listMembers).mockClear();
  render(<StartPage />);
  expect(await screen.findByText(/A steward can change that/)).toBeTruthy();
  expect(listMembers).not.toHaveBeenCalled();
});

it.each([
  [0, "/start"],
  [3, "/studio"],
])("someone lands on the first steps while the memory is empty: %i facts", async (nodes, page) => {
  world({ nodes });
  render(<HomePage />);
  await waitFor(() => expect(replace).toHaveBeenCalledWith(page));
});

it("someone lands on the reviews when something waits for them", async () => {
  world({ nodes: 3 });
  vi.mocked(countReviews).mockResolvedValue({ waiting: 2, knowledge_bases: [] });
  render(<HomePage />);
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/reviews"));
});
