import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  countReviews: vi.fn(),
  getReview: vi.fn(),
  getReviewMode: vi.fn(),
  listReviews: vi.fn(),
  setReviewMode: vi.fn(),
  getSupersession: vi.fn().mockResolvedValue(false),
  getAgents: vi.fn(),
}));

import { useGraph } from "@/hooks/useGraph";
import { useWaitingReviews } from "@/hooks/useWaitingReviews";
import { countReviews, getReviewMode, listReviews, setReviewMode, type Review } from "@/lib/api";
import { Reviews } from "./page";

const entry = (id: string, extra: Partial<Review> = {}) =>
  ({ id, agent_id: "kb-1", kind: "text", status: "open", clearance: 1, created_at: "2026-12-23T10:00:00Z", erased: false, statements: [`Statement ${id}.`], actions: ["accept", "reject"], ...extra }) as Review;
const page = (reviews: Review[], more = false, may_decide = true) => ({ reviews, more, may_decide });

beforeEach(() => {
  for (const mock of [countReviews, getReviewMode, listReviews, setReviewMode]) vi.mocked(mock).mockReset();
  vi.mocked(countReviews).mockResolvedValue({ waiting: 0, knowledge_bases: [] });
  vi.mocked(getReviewMode).mockResolvedValue({ mode: "contributors", may_change: false });
  useWaitingReviews.setState({ waiting: 0, knowledge_bases: [] });
  useGraph.setState({ agentId: "kb-1", agents: [{ id: "kb-1", name: "Alpha" }, { id: "kb-2", name: "Beta" }] as never });
});

describe("Reviews", () => {
  it("shows what waits, and asks for older ones from the last it has", async () => {
    vi.mocked(listReviews).mockResolvedValueOnce(page([entry("a"), entry("b")], true)).mockResolvedValueOnce(page([entry("c")]));
    render(<Reviews agentId="kb-1" />);

    fireEvent.click(await screen.findByRole("button", { name: "Show older ones" }));

    await screen.findByText("Statement c.");
    expect(screen.getByText("Statement a.")).toBeTruthy();
    expect(listReviews).toHaveBeenLastCalledWith("kb-1", "open", "b");
    expect(screen.queryByRole("button", { name: "Show older ones" })).toBeNull();
  });

  it("explains an empty page when reviews are off", async () => {
    vi.mocked(getReviewMode).mockResolvedValue({ mode: "off", may_change: true });
    vi.mocked(listReviews).mockResolvedValue(page([]));
    render(<Reviews agentId="kb-1" />);

    expect(await screen.findByText(/Nothing is waiting\. Reviews are off here/)).toBeTruthy();
  });

  it("switches between the lists, and a slow answer for the last one does not win", async () => {
    let late: (value: ReturnType<typeof page>) => void = () => {};
    vi.mocked(listReviews).mockImplementation((_, status) =>
      status === "open" ? new Promise((resolve) => (late = resolve)) : Promise.resolve(page([entry("auto", { status: "automatic", actions: ["revert"] })]))
    );
    render(<Reviews agentId="kb-1" />);

    fireEvent.click(screen.getByRole("button", { name: "Replaced without asking" }));
    await screen.findByText("Statement auto.");
    await act(async () => late(page([entry("old")])));

    expect(screen.queryByText("Statement old.")).toBeNull();
    expect(screen.getByRole("button", { name: "Replaced without asking" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("lets a steward change who has to wait, and everyone else read it", async () => {
    vi.mocked(listReviews).mockResolvedValue(page([]));
    vi.mocked(getReviewMode).mockResolvedValue({ mode: "off", may_change: true });
    vi.mocked(setReviewMode).mockResolvedValue({ mode: "contributors" });
    const { unmount } = render(<Reviews agentId="kb-1" />);
    fireEvent.click(await screen.findByLabelText(/^Contributors/));
    expect(await screen.findByText("Who has to wait: Contributors")).toBeTruthy();
    expect(setReviewMode).toHaveBeenCalledWith("kb-1", "contributors");
    unmount();

    vi.mocked(getReviewMode).mockResolvedValue({ mode: "contributors", may_change: false });
    render(<Reviews agentId="kb-1" />);
    expect(await screen.findByText(/Only stewards can change this/)).toBeTruthy();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it("says when changing the setting failed, and keeps showing the old one", async () => {
    vi.mocked(listReviews).mockResolvedValue(page([]));
    vi.mocked(getReviewMode).mockResolvedValue({ mode: "off", may_change: true });
    vi.mocked(setReviewMode).mockRejectedValue(new Error("Not permitted."));
    render(<Reviews agentId="kb-1" />);

    fireEvent.click(await screen.findByLabelText(/^Everyone/));

    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Not permitted."));
    expect(screen.getByText("Who has to wait: Off")).toBeTruthy();
  });

  it("tells those who cannot decide that this is about their own proposals", async () => {
    vi.mocked(listReviews).mockResolvedValue(page([entry("mine", { actions: [] })], false, false));
    render(<Reviews agentId="kb-1" />);

    expect(await screen.findByText(/What you proposed, and what became of it/)).toBeTruthy();
    expect(screen.queryByText("When a fact changes")).toBeNull();
  });

  it("points to other knowledge bases where something waits", async () => {
    vi.mocked(listReviews).mockResolvedValue(page([]));
    vi.mocked(countReviews).mockResolvedValue({ waiting: 2, knowledge_bases: [{ agent_id: "kb-2", waiting: 2 }] });
    render(<Reviews agentId="kb-1" />);

    fireEvent.click(await screen.findByRole("button", { name: "Beta (2)" }));

    expect(useGraph.getState().agentId).toBe("kb-2");
  });

  it("says when something new arrived, without moving what is being read", async () => {
    vi.mocked(listReviews).mockResolvedValueOnce(page([entry("a")])).mockResolvedValueOnce(page([entry("b"), entry("a")]));
    vi.mocked(countReviews).mockResolvedValue({ waiting: 1, knowledge_bases: [{ agent_id: "kb-1", waiting: 1 }] });
    render(<Reviews agentId="kb-1" />);
    await screen.findByText("Statement a.");
    await waitFor(() => expect(useWaitingReviews.getState().waiting).toBe(1));
    expect(screen.queryByText(/Something new is waiting/)).toBeNull();

    act(() => useWaitingReviews.setState({ waiting: 2, knowledge_bases: [{ agent_id: "kb-1", waiting: 2 }] }));
    expect(screen.queryByText("Statement b.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show it" }));

    await screen.findByText("Statement b.");
  });

  it("says why nothing could be loaded, and tries again", async () => {
    vi.mocked(listReviews).mockRejectedValueOnce(new Error("API rate limit exceeded")).mockResolvedValueOnce(page([entry("a")]));
    render(<Reviews agentId="kb-1" />);

    expect((await screen.findByRole("alert")).textContent).toBe("API rate limit exceeded");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    await screen.findByText("Statement a.");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
