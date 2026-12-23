import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  createServiceAccount: vi.fn(), createUser: vi.fn(), listMembers: vi.fn(), listPrincipals: vi.fn(),
  removeMember: vi.fn(), setMemberRole: vi.fn(), getAgents: vi.fn(), whoAmI: vi.fn(),
}));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useGraph } from "@/hooks/useGraph";
import { getAgents, listMembers, listPrincipals, removeMember, whoAmI } from "@/lib/api";
import MembersPage from "./page";

const NOBODY = "Nobody has a role on this knowledge base yet.";

beforeEach(() => {
  vi.mocked(whoAmI).mockResolvedValue({ org_actions: ["org.manage_principals"] } as never);
  vi.mocked(getAgents).mockResolvedValue([{ id: "kb-1", name: "Alpha" }] as never);
  vi.mocked(listPrincipals).mockRejectedValue(new Error("Not permitted."));
  useGraph.setState({ agentId: "kb-1", agents: [{ id: "kb-1", name: "Alpha", actions: ["kb.read", "kb.manage"] }] as never, agentsLoaded: true, agentsError: null });
});

describe("Members", () => {
  it("does not say that nobody has access when it may not know", async () => {
    vi.mocked(listMembers).mockRejectedValue(new Error("Not permitted on this knowledge base."));
    render(<MembersPage />);

    expect((await screen.findByText("Not permitted on this knowledge base.")).getAttribute("role")).toBe("alert");
    expect(screen.queryByText(NOBODY)).toBeNull();
  });

  it("asks before someone loses their role", async () => {
    vi.mocked(listMembers).mockResolvedValue([{ id: "p1", name: "Ana", role: "reader", kind: "user" }]);
    vi.mocked(removeMember).mockResolvedValue({});
    render(<MembersPage />);

    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    expect((await screen.findByRole("dialog")).textContent).toContain("Remove Ana?");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(removeMember).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    await waitFor(() => expect(removeMember).toHaveBeenCalledWith("kb-1", "p1"));
  });

  it("offers nothing that will be refused", async () => {
    vi.mocked(listMembers).mockClear();
    useGraph.setState({ agents: [{ id: "kb-1", name: "Alpha", actions: ["kb.read"] }] as never });
    render(<MembersPage />);

    expect(await screen.findByText(/^Only stewards of this knowledge base can see/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add" })).toBeNull();
    expect(listMembers).not.toHaveBeenCalled();
  });

  it("says so when it is true", async () => {
    vi.mocked(listMembers).mockResolvedValue([]);
    render(<MembersPage />);

    expect(await screen.findByText(NOBODY)).toBeTruthy();
  });
});
