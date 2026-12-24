import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ answerStillTrue: vi.fn(), listOldFacts: vi.fn(), setAskAfter: vi.fn(), undoReview: vi.fn() }));

import { answerStillTrue, listOldFacts, setAskAfter, undoReview, type StillTrue as Found } from "@/lib/api";
import StillTrue from "./StillTrue";

const found: Found = {
  after_days: 180, total: 2, may_decide: true, may_change: true,
  facts: [
    { id: "f1", text: "The canteen is on the second floor.", written_at: "2025-01-01T00:00:00Z", written_by: "Ana" },
    { id: "f2", text: "We deploy with Heroku.", written_at: "2025-02-01T00:00:00Z", last_used_at: "2025-03-01T00:00:00Z" },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listOldFacts).mockResolvedValue(found);
  vi.mocked(answerStillTrue).mockResolvedValue({ id: "d1" } as never);
  vi.mocked(undoReview).mockResolvedValue({} as never);
  vi.mocked(setAskAfter).mockResolvedValue({});
});

it("keeps one, retires another, and takes that back", async () => {
  render(<StillTrue agentId="kb" />);

  expect((await screen.findByText(/written by Ana/)).textContent).toContain("never used in an answer");
  fireEvent.click(screen.getAllByRole("button", { name: "Still true" })[0]);
  await waitFor(() => expect(answerStillTrue).toHaveBeenCalledWith("kb", "f1", true));
  expect(await screen.findByText(/^Still true, asked again later/)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "No longer true" }));
  await waitFor(() => expect(answerStillTrue).toHaveBeenLastCalledWith("kb", "f2", false));
  expect(await screen.findByText(/^Retired/)).toBeTruthy();
  fireEvent.click(screen.getAllByRole("button", { name: "Undo" })[1]);
  await waitFor(() => expect(undoReview).toHaveBeenCalledWith("d1"));
  expect(await screen.findByRole("button", { name: "No longer true" })).toBeTruthy();
});

it("can be asked later or never, by a steward", async () => {
  render(<StillTrue agentId="kb" />);
  fireEvent.change(await screen.findByLabelText("Ask after"), { target: { value: "0" } });
  await waitFor(() => expect(setAskAfter).toHaveBeenCalledWith("kb", 0));
});

it("only shows them to who may not decide", async () => {
  vi.mocked(listOldFacts).mockResolvedValue({ ...found, may_decide: false, may_change: false });
  render(<StillTrue agentId="kb" />);
  expect(await screen.findByText("We deploy with Heroku.")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
  expect((screen.getByLabelText("Ask after") as HTMLSelectElement).disabled).toBe(true);
});

it("says why there is nothing", async () => {
  vi.mocked(listOldFacts).mockResolvedValue({ ...found, facts: [], total: 0 });
  const { unmount } = render(<StillTrue agentId="kb" />);
  expect(await screen.findByText(/^Everything here was/)).toBeTruthy();
  unmount();
  vi.mocked(listOldFacts).mockResolvedValue({ ...found, facts: [], total: 0, after_days: 0 });
  render(<StillTrue agentId="kb" />);
  expect(await screen.findByText("This knowledge base does not ask.")).toBeTruthy();
});
