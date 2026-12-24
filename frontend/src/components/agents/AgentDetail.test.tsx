import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const toast = vi.fn();
vi.mock("@/lib/auth", () => ({ authFetch: vi.fn() }));
vi.mock("@/lib/api", () => ({ importAgentGraph: vi.fn(), whoAmI: vi.fn(), getAgents: vi.fn() }));
vi.mock("@/components/shared/Toast", () => ({ useToast: () => ({ toast }) }));

vi.mock("./AgentCard", () => ({ default: () => null }));
vi.mock("@/components/shared/HibernationCadence", () => ({ default: () => null }));

import { useMe } from "@/hooks/useAccess";
import { useGraph } from "@/hooks/useGraph";
import { whoAmI } from "@/lib/api";
import { authFetch } from "@/lib/auth";
import AgentDetail from "./AgentDetail";

const agent = { id: "kb-1", name: "Alpha", tenant_id: "t-1", permissions: [], clearance_level: 1, created_at: "2026-01-01T00:00:00Z" } as never;

function signedIn(actions: string[], org_actions: string[] = []) {
  useMe.getState().forget();
  vi.mocked(whoAmI).mockResolvedValue({ org_actions } as never);
  useGraph.setState({ agents: [{ id: "kb-1", name: "Alpha", actions }] as never, agentsLoaded: true });
}

beforeEach(() => {
  toast.mockReset();
  signedIn(["kb.read", "kb.edit", "kb.manage"]);
});

describe("what a role may do with an agent", () => {
  it("offers export to stewards and import to administrators", async () => {
    const { unmount } = render(<AgentDetail agent={agent} onDelete={vi.fn()} onRotate={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Export Brain" })).toBeTruthy();
    await waitFor(() => expect(whoAmI).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Import Brain" })).toBeNull();
    unmount();

    signedIn(["kb.read"], ["org.admin"]);
    render(<AgentDetail agent={agent} onDelete={vi.fn()} onRotate={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Import Brain" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Export Brain" })).toBeNull();
  });
});

describe("Export Brain", () => {
  it("says why nothing was downloaded", async () => {
    vi.mocked(authFetch).mockResolvedValue({ ok: false, status: 403, json: async () => ({ detail: "Not permitted on this knowledge base." }) } as never);
    render(<AgentDetail agent={agent} onDelete={vi.fn()} onRotate={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Export Brain" }));
    await waitFor(() => expect(toast).toHaveBeenCalledWith("Export failed: Not permitted on this knowledge base.", "error"));

    vi.mocked(authFetch).mockRejectedValue(new TypeError("Failed to fetch"));
    fireEvent.click(screen.getByRole("button", { name: "Export Brain" }));
    await waitFor(() => expect(toast).toHaveBeenLastCalledWith("Export failed: the API could not be reached.", "error"));
  });
});
