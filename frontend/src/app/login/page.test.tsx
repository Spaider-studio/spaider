import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const replace = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }) }));
vi.mock("@/lib/api", () => ({ whoAmI: vi.fn(), getAgents: vi.fn() }));
vi.mock("@/lib/auth", async (original) => ({ ...(await original<typeof import("@/lib/auth")>()), signIn: vi.fn() }));

import { signIn, SignInError } from "@/lib/auth";
import LoginPage from "./page";

beforeEach(() => {
  replace.mockReset();
  vi.mocked(signIn).mockReset().mockResolvedValue();
  window.history.replaceState(null, "", "/login");
});

async function tryKey(key: string) {
  fireEvent.change(screen.getByLabelText("Or paste your API key"), { target: { value: key } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("the sign-in page", () => {
  it("says which command signs in and where a key comes from", () => {
    render(<LoginPage />);
    expect(screen.getByText("spaider studio")).toBeTruthy();
    expect(screen.getByLabelText("Or paste your API key").getAttribute("aria-describedby")).toBe("api-key-help");
    expect(screen.getByRole("link", { name: "More about signing in" }).getAttribute("href")).toContain("docs/studio.md");
  });

  it("goes on to the page that was asked for", async () => {
    window.history.replaceState(null, "", "/login?next=%2Freviews");
    render(<LoginPage />);
    await tryKey(" sk-1 ");
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/reviews"));
    expect(signIn).toHaveBeenCalledWith({ api_key: "sk-1" });
  });

  it("signs in with the code from the terminal, and takes it out of the address", async () => {
    window.history.replaceState(null, "", "/login#code=lc-1");
    render(<LoginPage />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/"));
    expect(signIn).toHaveBeenCalledTimes(1);
    expect(signIn).toHaveBeenCalledWith({ code: "lc-1" });
    expect(window.location.href).not.toContain("lc-1");
  });

  it("gives the reason, and says how to start a server that does not answer", async () => {
    vi.mocked(signIn).mockRejectedValueOnce(new SignInError("refused", "This account is disabled."));
    render(<LoginPage />);
    await tryKey("sk-1");
    expect((await screen.findByRole("alert")).textContent).toBe("This account is disabled.");

    vi.mocked(signIn).mockRejectedValueOnce(new SignInError("unreachable", "The server does not answer."));
    await tryKey("sk-1");
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("spaider up"));
    expect(replace).not.toHaveBeenCalled();
  });
});
