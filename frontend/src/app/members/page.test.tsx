import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  createServiceAccount: vi.fn(), createUser: vi.fn(), listMembers: vi.fn(), listPrincipals: vi.fn(),
  removeMember: vi.fn(), setMemberRole: vi.fn(), getAgents: vi.fn(),
}));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useGraph } from "@/hooks/useGraph";
import { getAgents, listMembers, listPrincipals } from "@/lib/api";
import MembersPage from "./page";

const NOBODY = "Nobody has a role on this knowledge base yet.";

beforeEach(() => {
  vi.mocked(getAgents).mockResolvedValue([{ id: "kb-1", name: "Alpha" }] as never);
  vi.mocked(listPrincipals).mockRejectedValue(new Error("Not permitted."));
  useGraph.setState({ agentId: "kb-1", agents: [{ id: "kb-1", name: "Alpha" }] as never, agentsError: null });
});

describe("Members", () => {
  it("does not say that nobody has access when it may not know", async () => {
    vi.mocked(listMembers).mockRejectedValue(new Error("Not permitted on this knowledge base."));
    render(<MembersPage />);

    expect((await screen.findByText("Not permitted on this knowledge base.")).getAttribute("role")).toBe("alert");
    expect(screen.queryByText(NOBODY)).toBeNull();
  });

  it("says so when it is true", async () => {
    vi.mocked(listMembers).mockResolvedValue([]);
    render(<MembersPage />);

    expect(await screen.findByText(NOBODY)).toBeTruthy();
  });
});
