import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  createServiceAccount: vi.fn(), createUser: vi.fn(), listMembers: vi.fn(), listPrincipals: vi.fn(),
  disablePrincipal: vi.fn(), enablePrincipal: vi.fn(), setClearance: vi.fn(),
  removeMember: vi.fn(), setMemberRole: vi.fn(), getAgents: vi.fn(), whoAmI: vi.fn(),
}));
// Tested by itself.
vi.mock("./Groups", () => ({ default: () => null }));
vi.mock("@/components/layout/DashboardShell", () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

import { useMe } from "@/hooks/useAccess";
import { useGraph } from "@/hooks/useGraph";
import {
  disablePrincipal, enablePrincipal, getAgents, listMembers, listPrincipals, removeMember, setClearance, whoAmI,
} from "@/lib/api";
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

  describe("accounts", () => {
    const people = [
      { id: "me", name: "Olga", kind: "user", org_role: "owner", clearance_level: 5, disabled: false },
      { id: "p1", name: "Ana", kind: "user", org_role: "member", clearance_level: 1, disabled: false },
      { id: "p2", name: "Ben", kind: "user", org_role: "member", clearance_level: 2, disabled: true },
    ];
    beforeEach(() => {
      vi.mocked(whoAmI).mockResolvedValue({ id: "me", org_actions: ["org.manage_principals"] } as never);
      useMe.getState().forget();
      vi.mocked(listMembers).mockResolvedValue([{ id: "p1", name: "Ana", role: "reader", kind: "user", clearance_level: 1 }]);
      vi.mocked(listPrincipals).mockResolvedValue(people);
    });

    it("shows and changes clearance, but not your own", async () => {
      vi.mocked(setClearance).mockResolvedValue({});
      render(<MembersPage />);

      const select = (await screen.findByLabelText("Clearance for Ana")) as HTMLSelectElement;
      expect(select.value).toBe("1");
      fireEvent.change(select, { target: { value: "3" } });
      await waitFor(() => expect(setClearance).toHaveBeenCalledWith("p1", 3));
      await waitFor(() => expect((screen.getByLabelText("Clearance for Olga") as HTMLSelectElement).disabled).toBe(true));
    });

    it("asks before an account is disabled", async () => {
      vi.mocked(disablePrincipal).mockResolvedValue({});
      render(<MembersPage />);

      await screen.findByLabelText("Clearance for Ana");
      await waitFor(() => expect((screen.getAllByRole("button", { name: "Disable" })[0] as HTMLButtonElement).disabled).toBe(true));
      fireEvent.click(screen.getAllByRole("button", { name: "Disable" })[1]);
      expect((await screen.findByRole("dialog")).textContent).toContain("Disable Ana?");
      expect(disablePrincipal).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Disable" }));
      await waitFor(() => expect(disablePrincipal).toHaveBeenCalledWith("p1"));
    });

    it("shows a disabled account and enables it again with a new key", async () => {
      vi.mocked(enablePrincipal).mockResolvedValue({ api_key: "sk-fresh" });
      render(<MembersPage />);

      expect(await screen.findByText("disabled")).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Enable" }));
      await waitFor(() => expect(enablePrincipal).toHaveBeenCalledWith("p2"));
      expect(await screen.findByText(/New key for Ben/)).toBeTruthy();
      expect(document.body.textContent).toContain("sk-fresh");
    });
  });
});
