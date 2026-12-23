import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ getAgents: vi.fn(), deleteAgent: vi.fn() }));
vi.mock("@/components/shared/Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));
for (const name of ["layout/Sidebar", "layout/Header", "shared/SystemSettingsToggle", "shared/ServiceConnectivityPanel"]) {
  vi.doMock(`@/components/${name}`, () => ({ default: () => null }));
}

afterEach(() => vi.unstubAllGlobals());

async function show(services: Record<string, string>) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ json: async () => ({ version: "0.7.0", services }) }));
  const { default: SettingsPage } = await import("./page");
  render(<SettingsPage />);
  await screen.findByText("0.7.0");
}

describe("Settings", () => {
  it.each([
    [{ kafka: "disabled" }, "In the API, without Kafka"],
    [{ kafka: "ok" }, "Apache Kafka"],
    [{ kafka: "unavailable" }, "Apache Kafka"],
  ])("names the streaming that is really used: %o", async (services, text) => {
    await show(services);
    expect(screen.getByText(text)).toBeTruthy();
  });

  it("lists only shortcuts that do something", async () => {
    await show({});
    for (const gone of ["Focus search", "Refresh graph", "Clear selection / close panels"]) expect(screen.queryByText(gone)).toBeNull();
    expect(screen.getByText("Open command palette")).toBeTruthy();
  });
});
