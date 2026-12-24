import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ rotateOwnKey: vi.fn() }));
vi.mock("@/lib/auth", () => ({ signIn: vi.fn(), stayOnPage: vi.fn() }));

import { rotateOwnKey } from "@/lib/api";
import { signIn, stayOnPage } from "@/lib/auth";
import OwnKey from "./OwnKey";

it("asks first, then signs in again with the new key and shows it, even if that fails", async () => {
  vi.mocked(rotateOwnKey).mockResolvedValue({ api_key: "sk-new" });
  vi.mocked(signIn).mockRejectedValue(new Error("The server does not answer."));
  render(<OwnKey />);

  fireEvent.click(screen.getByRole("button", { name: "Replace my key" }));
  expect(rotateOwnKey).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: "Replace" }));

  expect(await screen.findByText("Your new key")).toBeTruthy();
  expect(document.body.textContent).toContain("sk-new");
  await waitFor(() => expect(signIn).toHaveBeenCalledWith({ api_key: "sk-new" }));
  expect((await screen.findByRole("alert")).textContent).toContain("does not answer");

  // Nothing leads away from the key until it is put away.
  expect(vi.mocked(stayOnPage).mock.calls).toEqual([[true]]);
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(vi.mocked(stayOnPage).mock.calls).toEqual([[true], [false]]);
  expect(document.body.textContent).not.toContain("sk-new");
});
