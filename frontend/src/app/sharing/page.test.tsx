import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  approveGrant: vi.fn(), createKpr: vi.fn(), decideKpr: vi.fn(), denyGrant: vi.fn(), getAgents: vi.fn(), getKpr: vi.fn(),
  listGrants: vi.fn(), listKprs: vi.fn(), recall: vi.fn(), requestGrant: vi.fn(), revokeGrant: vi.fn(), whoAmI: vi.fn(),
}));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useGraph } from "@/hooks/useGraph";
import { createKpr, getAgents, listGrants, listKprs, recall, requestGrant } from "@/lib/api";
import SharingPage from "./page";

const ALL = ["kb.read", "kb.write", "kb.edit", "kb.manage"];
const DAY = 86_400_000;
const grant = (more: object) => ({
  id: Math.random().toString(), source_kb: "kb-2", target_kb: "kb-1", status: "approved", max_clearance: 1, ...more,
});

function as(actions: string[], others = [{ id: "kb-2", name: "Beta", actions: ALL }]) {
  const agents = [{ id: "kb-1", name: "Alpha", actions }, ...others];
  vi.mocked(getAgents).mockResolvedValue(agents as never);
  useGraph.setState({ agentId: "kb-1", agents: agents as never, agentsLoaded: true, agentsError: null });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listGrants).mockResolvedValue([]);
  vi.mocked(listKprs).mockResolvedValue([]);
  as(ALL);
});

describe("Sharing", () => {
  it("says until when a grant applies, and that it is over", async () => {
    vi.mocked(listGrants).mockResolvedValue([
      grant({ expires_at: new Date(Date.now() + 10 * DAY).toISOString() }),
      grant({ expires_at: new Date(Date.now() - DAY).toISOString() }),
      grant({ expires_at: null }),
    ] as never);
    render(<SharingPage />);

    const [running, over, endless] = await screen.findAllByText(/up to clearance 1/);
    expect(running.textContent).toMatch(/^active, .*, until /);
    expect(over.textContent).toMatch(/^over, .*, ended on /);
    expect(endless.textContent).toContain("without an end");
    // What is over needs no revoking.
    expect(screen.getAllByRole("button", { name: "Revoke" })).toHaveLength(2);
  });

  it("names a knowledge base that the person cannot open", async () => {
    as(["kb.read"], []);
    vi.mocked(listGrants).mockResolvedValue([grant({ source_name: "Payroll", target_name: "Alpha" })] as never);
    render(<SharingPage />);

    expect(await screen.findByText(/Payroll → Alpha/)).toBeTruthy();
    expect(screen.queryByText(/kb-2/)).toBeNull();
  });

  it("asks for access with an end", async () => {
    vi.mocked(requestGrant).mockResolvedValue({} as never);
    render(<SharingPage />);

    fireEvent.change(await screen.findByLabelText(/^Let Alpha read from/), { target: { value: "kb-2" } });
    fireEvent.change(screen.getByLabelText("Ends"), { target: { value: "30" } });
    fireEvent.click(screen.getByRole("button", { name: "Request access" }));
    await waitFor(() => expect(requestGrant).toHaveBeenCalled());
    const { expires_at, ...body } = vi.mocked(requestGrant).mock.calls[0][0];
    expect(body).toEqual({ source_kb: "kb-2", target_kb: "kb-1", max_clearance: 1 });
    expect(Math.round((Date.parse(expires_at!) - Date.now()) / DAY)).toBe(30);
  });

  it("proposes what was found and ticked in another knowledge base", async () => {
    vi.mocked(recall).mockResolvedValue([
      { type: "node", id: "f1", kind: "FACT", text: "We deploy the shop with Heroku.", score: 1 },
      { type: "node", id: "f2", kind: "FACT", text: "The shop is open source.", score: 0.4 },
      { type: "episode", id: "e1", kind: "observation", text: "A note", score: 0.3 },
    ]);
    vi.mocked(createKpr).mockResolvedValue({} as never);
    render(<SharingPage />);

    fireEvent.click(await screen.findByText("Propose knowledge from another knowledge base"));
    fireEvent.change(screen.getByLabelText("Copy from"), { target: { value: "kb-2" } });
    fireEvent.change(screen.getByLabelText("What about?"), { target: { value: "deploy" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    fireEvent.click(await screen.findByLabelText("We deploy the shop with Heroku."));
    expect(screen.queryByText("A note")).toBeNull();
    fireEvent.change(screen.getByLabelText("Title of the proposal"), { target: { value: "How we deploy" } });
    vi.mocked(listKprs).mockResolvedValue([{ id: "k1", source_kb: "kb-2", target_kb: "kb-1", title: "How we deploy", status: "open", created_at: "" }]);
    fireEvent.click(screen.getByRole("button", { name: "Propose 1 for Alpha" }));

    expect(await screen.findByText("How we deploy")).toBeTruthy();
    expect(recall).toHaveBeenCalledWith("kb-2", "deploy");
    expect(createKpr).toHaveBeenCalledWith({ source_kb: "kb-2", target_kb: "kb-1", node_ids: ["f1"], title: "How we deploy" });
  });

  it("says who may propose, instead of refusing afterwards", async () => {
    as(["kb.read"]);
    render(<SharingPage />);

    const note = await screen.findByText(/^Only contributors, editors and stewards of this knowledge base can propose/);
    expect(note).toBeTruthy();
    expect(within(document.body).queryByText(/for now/)).toBeNull();
  });
});
