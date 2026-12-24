import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ getSystemSettings: vi.fn(), setReflectionEnabled: vi.fn() }));

import { getSystemSettings, setReflectionEnabled } from "@/lib/api";
import SystemSettingsToggle from "./SystemSettingsToggle";

it("says why the switch did not move", async () => {
  vi.mocked(getSystemSettings).mockResolvedValue({ auto_reflection: false } as never);
  vi.mocked(setReflectionEnabled).mockRejectedValue(new Error("Not permitted in this organization."));
  render(<SystemSettingsToggle />);

  fireEvent.click(await screen.findByRole("switch", { name: "Autonomous Reflection Engine" }));

  expect((await screen.findByRole("alert")).textContent).toBe("Not changed: Not permitted in this organization.");
  expect(screen.getByRole("switch").getAttribute("aria-checked")).toBe("false");
});
