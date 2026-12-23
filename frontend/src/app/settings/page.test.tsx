import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ getAgents: vi.fn(), deleteAgent: vi.fn(), whoAmI: vi.fn() }));
vi.mock("@/components/shared/Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock("@/components/layout/Sidebar", () => ({ default: () => null }));
vi.mock("@/components/layout/Header", () => ({ default: () => null }));
vi.mock("@/components/shared/SystemSettingsToggle", () => ({ default: () => <button>Reflection</button> }));
vi.mock("@/components/shared/ServiceConnectivityPanel", () => ({ default: () => null }));

import { useMe } from "@/hooks/useAccess";
import { useGraph } from "@/hooks/useGraph";
import { getAgents, whoAmI } from "@/lib/api";
import SettingsPage from "./page";

beforeEach(() => {
  useMe.getState().forget();
  useGraph.setState({ agents: [], agentsLoaded: false });
  vi.mocked(getAgents).mockResolvedValue([]);
  vi.mocked(whoAmI).mockResolvedValue({ org_actions: ["org.admin"] } as never);
});
afterEach(() => vi.unstubAllGlobals());

async function show(health: object) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ json: async () => health }));
  render(<SettingsPage />);
  await screen.findByText("Version");
}
const valueOf = (label: string) => screen.getByText(label).nextSibling?.textContent;

describe("Settings", () => {
  it("names what this server really uses, also without Docker", async () => {
    const off = { redis: "disabled", kafka: "disabled", clickhouse: "disabled" };
    await show({ version: "0.7.0", runtime: "native", services: { neo4j: "ok", ...off } });

    expect(await screen.findByText("0.7.0")).toBeTruthy();
    expect(["Runs", "Knowledge", "Short-term data", "Queue", "Audit log and usage"].map(valueOf)).toEqual([
      "Directly on this machine", "Neo4j", "In the API, without Redis", "In the API, without Kafka", "In Neo4j, without ClickHouse",
    ]);
  });

  it("says when something it uses does not answer", async () => {
    await show({ version: "0.7.0", runtime: "container", services: { neo4j: "ok", redis: "ok", kafka: "unavailable", clickhouse: "ok" } });

    expect(await screen.findByText("Apache Kafka (not reachable)")).toBeTruthy();
    expect([valueOf("Runs"), valueOf("Audit log and usage")]).toEqual(["In a container", "ClickHouse"]);
    // Kafka keeps messages for a while, whatever is erased here.
    expect(screen.getByText(/messages in Kafka/)).toBeTruthy();
  });

  it("claims nothing when the server does not answer", async () => {
    await show({ healthy: false });

    expect(await screen.findAllByText("unknown")).toHaveLength(6);
    expect(screen.queryByText("Compliant")).toBeNull();
  });

  it("lets only stewards erase, and only administrators change the server", async () => {
    vi.mocked(whoAmI).mockResolvedValue({ org_actions: [] } as never);
    vi.mocked(getAgents).mockResolvedValue([
      { id: "kb-1", name: "Mine", actions: ["kb.read", "kb.manage"] }, { id: "kb-2", name: "Theirs", actions: ["kb.read"] },
    ] as never);
    await show({});

    expect(await screen.findByText("Mine")).toBeTruthy();
    expect(screen.queryByText("Theirs")).toBeNull();
    expect((screen.getByRole("button", { name: "Reflection" }).closest("fieldset") as HTMLFieldSetElement).disabled).toBe(true);
    expect(screen.getByRole("note").textContent).toContain("Only administrators");
  });

  it("lists only shortcuts that do something", async () => {
    await show({});
    for (const gone of ["Focus search", "Refresh graph", "Clear selection / close panels"]) expect(screen.queryByText(gone)).toBeNull();
    expect(screen.getByText("Open command palette")).toBeTruthy();
  });
});
