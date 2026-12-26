import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const may = vi.hoisted(() => ({ admin: true }));
vi.mock("@/hooks/useAccess", () => ({ useOrgMay: () => may.admin }));

import ModelNotice from "./ModelNotice";

const health = (model_ends: object | null, trained_model_ends: object | null = null) => {
  const fetching = vi.fn().mockResolvedValue({ json: async () => ({ model_ends, trained_model_ends }) });
  vi.stubGlobal("fetch", fetching);
  return fetching;
};
afterEach(() => {
  vi.unstubAllGlobals();
  may.admin = true;
});

describe("ModelNotice", () => {
  it("says when a model ends and how to change it", async () => {
    health({ model: "gpt-4o", on: "2999-01-14", use: "gpt-6-luna", setting: "LLM_MODEL" });
    render(<ModelNotice />);
    expect(await screen.findByText(/switches gpt-4o off on 14 January 2999/)).toBeTruthy();
    expect(screen.getByText("spaider model gpt-6-luna")).toBeTruthy();
  });

  it("says that nothing is learned once the day has come", async () => {
    health({ model: "claude-sonnet-4-5", on: "2020-11-30", use: "claude-haiku-5-5", setting: "LLM_MODEL" });
    render(<ModelNotice />);
    expect(await screen.findByText(/Nothing new is learned until you change/)).toBeTruthy();
  });

  it("says when a trained answer model ends, and how to leave it", async () => {
    health(null, { from: "gpt-4o-mini", on: "2999-01-14" });
    render(<ModelNotice />);
    expect(await screen.findByText(/trained from gpt-4o-mini. The provider switches it off on 14 January 2999/)).toBeTruthy();
    expect(screen.getByText("spaider finetune rollback <knowledge base>")).toBeTruthy();
  });

  it("is silent for a model that stays, and for everyone who cannot change it", async () => {
    const asked = health(null);
    const { container, unmount } = render(<ModelNotice />);
    await waitFor(() => expect(asked).toHaveBeenCalled());
    expect(container.innerHTML).toBe("");
    unmount();

    may.admin = false;
    const again = health({ model: "gpt-4o", on: "2999-01-14", use: "gpt-6-luna", setting: "LLM_MODEL" });
    expect(render(<ModelNotice />).container.innerHTML).toBe("");
    expect(again).not.toHaveBeenCalled();
  });
});
