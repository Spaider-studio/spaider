import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  acceptReview: vi.fn(),
  getReview: vi.fn(),
  keepBothReview: vi.fn(),
  rejectReview: vi.fn(),
  undoReview: vi.fn(),
}));

import { acceptReview, getReview, keepBothReview, rejectReview, undoReview, type Review } from "@/lib/api";
import ReviewCard from "./ReviewCard";

const proposal: Review = {
  id: "3f2a91c0de",
  agent_id: "kb-1",
  kind: "text",
  status: "open",
  source: "claude-code",
  clearance: 1,
  created_by_name: "coding-agent",
  created_at: "2026-12-23T10:00:00+00:00",
  erased: false,
  statements: ["We deploy with Fly.io."],
  actions: ["accept", "reject"],
};
const dispute: Review = {
  ...proposal,
  kind: "dispute",
  against: ["We deploy with Heroku."],
  against_written: [{ by_name: "dana", at: "2026-11-02T10:00:00+00:00" }],
  actions: ["accept", "reject", "keep-both"],
};

const onChanged = vi.fn();
const button = (name: string | RegExp) => screen.getByRole("button", { name });

async function show(review: Review, full: Partial<Review> = {}) {
  vi.mocked(getReview).mockResolvedValue({ ...review, ...full });
  render(<ReviewCard review={review} onChanged={onChanged} />);
  fireEvent.click(screen.getAllByRole("button")[0]);
  await waitFor(() => expect(screen.queryByText("Loading…")).toBeNull());
}

beforeEach(() => {
  for (const mock of [acceptReview, getReview, keepBothReview, rejectReview, undoReview, onChanged]) vi.mocked(mock).mockReset();
});
afterEach(() => vi.useRealTimers());

describe("ReviewCard", () => {
  it("offers nothing to press before the proposal was opened", () => {
    render(<ReviewCard review={proposal} onChanged={onChanged} />);

    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(button(/We deploy with Fly.io/).getAttribute("aria-expanded")).toBe("false");
  });

  it("shows the whole text before it can be accepted, not the shortened one of the list", async () => {
    await show({ ...proposal, statements: ["Step 1…"], truncated: true }, { statements: ["Step 1", "Step 2: delete all"], truncated: false });

    expect(screen.getByText("Step 2: delete all")).toBeTruthy();
    expect(button("Accept")).toBeTruthy();
  });

  it("offers only what the server allows", async () => {
    await show({ ...proposal, actions: [] });

    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Reject…" })).toBeNull();
    expect(screen.getByText("Someone else has to decide this.")).toBeTruthy();
  });

  it("shows markup as text", async () => {
    const nasty = '<img src=x onerror="alert(1)">';
    await show({ ...proposal, statements: [nasty] });

    expect(screen.getAllByText(nasty).length).toBeGreaterThan(0);
    expect(document.querySelector("img")).toBeNull();
  });

  it("accepts and names what it replaces, from the list and word for word", async () => {
    await show(proposal, {
      related: [
        { ref: "ab12", text: "We deploy with Heroku.", same: false },
        { ref: "cd34", text: "Deploys need two approvals.", same: false },
      ],
    });
    vi.mocked(acceptReview).mockResolvedValue({ ...proposal, status: "accepted", actions: ["revert"], result: { replaced: ["We deploy with Heroku."] } });

    fireEvent.click(screen.getByLabelText("We deploy with Heroku."));
    fireEvent.change(screen.getByLabelText("Another sentence, word for word"), { target: { value: " Heroku hosts us. " } });
    fireEvent.click(button("Accept"));

    await waitFor(() => expect(screen.getByRole("group", { name: "No longer current" }).textContent).toContain("Heroku"));
    expect(acceptReview).toHaveBeenCalledWith(proposal.id, ["ab12", "Heroku hosts us."]);
    expect(button("Undo…")).toBeTruthy();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("says that the memory already contains it, and that it was rejected before", async () => {
    await show(proposal, { related: [{ ref: "ab12", text: "We deploy with Fly.io.", same: true }], rejected_before: 1 });

    expect(screen.getByText("The memory already says the same.")).toBeTruthy();
    expect(screen.getByText("The same text was rejected before.")).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("follows an approval until the model is done", async () => {
    await show(proposal);
    vi.useFakeTimers();
    const writing: Review = { ...proposal, status: "applying", actions: [] };
    vi.mocked(acceptReview).mockResolvedValue(writing);
    vi.mocked(getReview).mockResolvedValueOnce(writing).mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ ...proposal, status: "accepted", actions: ["revert"] });

    await act(async () => fireEvent.click(button("Accept")));
    expect(screen.getByRole("status").textContent).toContain("you can leave this page");
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
    expect(onChanged).not.toHaveBeenCalled();

    // Still writing, then one failed question, then done.
    for (let i = 0; i < 3; i++) await act(async () => vi.advanceTimersByTimeAsync(2_000));
    expect(screen.queryByRole("status")).toBeNull();
    expect(button("Undo…")).toBeTruthy();
    expect(onChanged).toHaveBeenCalledTimes(1);

    const asked = vi.mocked(getReview).mock.calls.length;
    await act(async () => vi.advanceTimersByTimeAsync(10_000));
    expect(vi.mocked(getReview).mock.calls.length).toBe(asked);
  });

  it("says why nothing was written, and lets it be accepted again", async () => {
    await show({ ...proposal, error: "ConnectionError" });

    expect(screen.getByRole("alert").textContent).toContain("Nothing was written (ConnectionError)");
    expect(button("Accept")).toBeTruthy();
  });

  it("lets an interrupted approval be decided again instead of waiting forever", async () => {
    await show({ ...proposal, status: "applying", actions: ["accept", "revert"] });

    expect(screen.getByText(/was interrupted/)).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();
    expect(button("Accept")).toBeTruthy();
  });

  it("rejects with a reason", async () => {
    await show(proposal);
    vi.mocked(rejectReview).mockResolvedValue({ ...proposal, status: "rejected", actions: [], reason: "We never did." });

    fireEvent.click(button("Reject…"));
    fireEvent.change(screen.getByLabelText(/^Reason/), { target: { value: "We never did." } });
    fireEvent.click(button("Reject"));

    await waitFor(() => expect(screen.getByText(/Reason: We never did\./)).toBeTruthy());
    expect(rejectReview).toHaveBeenCalledWith(proposal.id, "We never did.");
  });

  it("shows both sides of a dispute with who wrote the older one, and keeps both if asked", async () => {
    await show(dispute);
    vi.mocked(keepBothReview).mockResolvedValue({ ...dispute, status: "kept_both", actions: ["revert"] });

    expect(within(screen.getByRole("group", { name: "New statement" })).getByText(/Fly.io/)).toBeTruthy();
    expect(within(screen.getByRole("group", { name: "Older statement" })).getByText(/Heroku/)).toBeTruthy();
    expect(screen.getByText(/written by dana/)).toBeTruthy();
    expect(button("Use the new one")).toBeTruthy();
    expect(button("Keep the old one…")).toBeTruthy();

    fireEvent.click(button("Both are true"));
    await waitFor(() => expect(button("Undo…")).toBeTruthy());
    expect(keepBothReview).toHaveBeenCalledWith(dispute.id);
  });

  it("asks before it undoes something, and shows what came back", async () => {
    await show({ ...proposal, status: "accepted", actions: ["revert"] });
    vi.mocked(undoReview).mockResolvedValue({ ...proposal, status: "reverted", actions: [], result: { restored: ["We deploy with Heroku."], left_as_is: [] } });

    fireEvent.click(button("Undo…"));
    expect(undoReview).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));

    await waitFor(() => expect(screen.getByRole("group", { name: "Current again" }).textContent).toContain("Heroku"));
  });

  it("shows what the other person decided when someone was faster", async () => {
    await show(proposal);
    vi.mocked(acceptReview).mockRejectedValue(new Error("This proposal is already rejected."));
    vi.mocked(getReview).mockResolvedValue({ ...proposal, status: "rejected", actions: [], decided_by_name: "sam", decided_at: "2026-12-23T11:00:00+00:00" });

    fireEvent.click(button("Accept"));

    await waitFor(() => expect(screen.getByText(/Rejected by sam/)).toBeTruthy());
    expect(screen.getByRole("alert").textContent).toContain("already rejected");
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
  });

  it("keeps a keyboard user in place after the pressed button is gone", async () => {
    await show(dispute);
    vi.mocked(keepBothReview).mockResolvedValue({ ...dispute, status: "kept_both", actions: ["revert"] });

    fireEvent.click(button("Both are true"));

    await waitFor(() => expect(document.activeElement).toBe(screen.getAllByRole("button")[0]));
  });

  it("says that a text was deleted instead of showing nothing", async () => {
    await show({ ...proposal, status: "rejected", erased: true, statements: [], actions: [] });

    expect(screen.getByText("The text was deleted. The decision stays on record.")).toBeTruthy();
  });

  it("can be tried again when the full text could not be loaded", async () => {
    vi.mocked(getReview).mockRejectedValueOnce(new Error("offline")).mockResolvedValue(proposal);
    render(<ReviewCard review={proposal} onChanged={onChanged} />);

    fireEvent.click(button(/Fly.io/));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("offline"));
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();

    fireEvent.click(button(/Fly.io/));
    fireEvent.click(button(/Fly.io/));
    await waitFor(() => expect(button("Accept")).toBeTruthy());
  });

  it("cannot be decided in the first moment after it opened by itself", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(getReview).mockResolvedValue(proposal);
    render(<ReviewCard review={proposal} onChanged={onChanged} isNext />);
    await waitFor(() => expect(button("Accept")).toHaveProperty("disabled", true));
    fireEvent.click(button("Accept"));
    expect(acceptReview).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(1100));
    expect(button("Accept")).toHaveProperty("disabled", false);
  });
});
