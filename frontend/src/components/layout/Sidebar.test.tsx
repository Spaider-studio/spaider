import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ usePathname: () => "/members" }));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

vi.mock("@/lib/api", () => ({ countReviews: vi.fn(), whoAmI: vi.fn() }));
vi.mock("@/lib/auth", () => ({ signOut: vi.fn() }));

import { useWaitingReviews } from "@/hooks/useWaitingReviews";
import { useGraph } from "@/hooks/useGraph";
import { useMe } from "@/hooks/useAccess";
import { countReviews, whoAmI } from "@/lib/api";
import { signOut } from "@/lib/auth";
import Sidebar from "./Sidebar";

beforeEach(() => {
  useMe.getState().forget();
  vi.mocked(whoAmI).mockResolvedValue({ org_actions: [] } as never);
  vi.mocked(countReviews).mockReset().mockResolvedValue({ waiting: 0, knowledge_bases: [] });
  useWaitingReviews.setState({ waiting: 0, knowledge_bases: [] });
});

describe("Sidebar review counter", () => {
  const link = () => document.querySelector('a[href="/reviews"]')!;

  it("says how many wait for me, also to a screen reader and when collapsed", async () => {
    vi.mocked(countReviews).mockResolvedValue({ waiting: 120, knowledge_bases: [] });
    render(<Sidebar />);

    await waitFor(() => expect(link().textContent).toContain("99+"));
    expect(link().textContent).toContain("120 waiting for you");
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(link().textContent).toContain("120 waiting for you");
  });

  it("shows nothing when nothing waits, or when the number is not known", async () => {
    vi.mocked(countReviews).mockRejectedValue(new Error("offline"));
    render(<Sidebar />);

    await waitFor(() => expect(countReviews).toHaveBeenCalled());
    expect(link().textContent).toBe("Reviews");
  });

  it("looks again every minute, but not in a hidden tab", async () => {
    vi.useFakeTimers();
    const visible = vi.spyOn(document, "visibilityState", "get");
    try {
      render(<Sidebar />);
      await act(async () => vi.advanceTimersByTimeAsync(60_000));
      expect(countReviews).toHaveBeenCalledTimes(2);

      visible.mockReturnValue("hidden");
      await act(async () => vi.advanceTimersByTimeAsync(180_000));
      expect(countReviews).toHaveBeenCalledTimes(2);

      visible.mockReturnValue("visible");
      await act(async () => document.dispatchEvent(new Event("visibilitychange")));
      expect(countReviews).toHaveBeenCalledTimes(3);
    } finally {
      visible.mockRestore();
      vi.useRealTimers();
    }
  });
});

describe("Sidebar and roles", () => {
  it("offers the overview of everything only to administrators", async () => {
    const { unmount } = render(<Sidebar />);
    await waitFor(() => expect(whoAmI).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    expect(screen.queryByText("All knowledge bases")).toBeNull();
    unmount();

    useMe.getState().forget();
    vi.mocked(whoAmI).mockResolvedValue({ org_actions: ["org.admin"] } as never);
    render(<Sidebar />);
    expect(await screen.findByText("All knowledge bases")).toBeTruthy();
  });
});

describe("Sidebar and the audit log", () => {
  it.each([
    [["kb.read"], "/learning"],
    [["kb.read", "kb.audit"], "/audit"],
  ])("leads someone with %j to a page they may see", async (actions, page) => {
    useGraph.setState({ agentId: "kb-1", agents: [{ id: "kb-1", name: "Alpha", actions }] as never, agentsLoaded: true });
    vi.mocked(whoAmI).mockResolvedValue({ org_actions: [] } as never);
    render(<Sidebar />);
    await waitFor(() => expect(screen.getByRole("link", { name: "Activity" }).getAttribute("href")).toBe(page));
  });
});

describe("Sidebar for an auditor", () => {
  it("leads to the audit log, though the knowledge base itself is not in their list", async () => {
    useGraph.setState({ agentId: null, agents: [], agentsLoaded: true });
    vi.mocked(whoAmI).mockResolvedValue({ org_actions: [], may_audit: true } as never);
    render(<Sidebar />);
    await waitFor(() => expect(whoAmI).toHaveBeenCalled());
    expect(screen.getByRole("link", { name: "Activity" }).getAttribute("href")).toBe("/audit");
  });
});

describe("Signing out", () => {
  it("says so if it did not work, and offers to try again", async () => {
    vi.mocked(whoAmI).mockResolvedValue({ name: "Ada", org_actions: [] } as never);
    vi.mocked(signOut).mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    render(<Sidebar />);

    fireEvent.click(await screen.findByRole("button", { name: "Sign out Ada" }));
    expect((await screen.findByRole("dialog")).textContent).toContain("Signing out did not work");

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(signOut).toHaveBeenCalledTimes(2);
  });
});

describe("Sidebar on a phone", () => {
  beforeEach(() => {
    vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }));
    return () => vi.unstubAllGlobals();
  });

  it("is a bar with what is used most, and what waits", async () => {
    vi.mocked(countReviews).mockResolvedValue({ waiting: 3, knowledge_bases: [] });
    render(<Sidebar />);

    const bar = screen.getByRole("navigation", { name: "Menu" });
    expect(await within(bar).findByText(", 3 waiting for you")).toBeTruthy();
    expect(within(bar).getAllByRole("link").map((link) => link.textContent)).toEqual(["Reviews3, 3 waiting for you", "Memory", "Activity"]);
  });

  it("has everything else behind More, until something is chosen or Escape is pressed", async () => {
    vi.mocked(whoAmI).mockResolvedValue({ name: "Ada", org_actions: [] } as never);
    render(<Sidebar />);
    const more = screen.getByRole("button", { name: "More" });
    fireEvent.click(more);
    expect(screen.getByRole("link", { name: "Settings" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "All knowledge bases" })).toBeNull();
    expect(await screen.findByRole("button", { name: "Sign out Ada" })).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("link", { name: "Settings" })).toBeNull();
    expect(document.activeElement).toBe(more);

    fireEvent.click(more);
    fireEvent.click(screen.getByRole("link", { name: "Settings" }));
    expect(more.getAttribute("aria-expanded")).toBe("false");
  });
});

describe("Sidebar without a server", () => {
  it("says so on a phone, also while the menu is closed", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }));
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    try {
      render(<Sidebar />);
      expect(await screen.findByRole("button", { name: /More.*API Offline/ })).toBeTruthy();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("Sidebar collapse button", () => {
  it("has a name, so a screen reader can tell what it does", () => {
    // It was a round icon-only button with no text, on every page of the Studio.
    render(<Sidebar />);

    expect(screen.getByRole("button", { name: "Collapse sidebar" })).toBeTruthy();
  });

  it("says which way it will go, and whether the sidebar is open", () => {
    render(<Sidebar />);
    const toggle = screen.getByRole("button", { name: "Collapse sidebar" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");

    fireEvent.click(toggle);

    const opened = screen.getByRole("button", { name: "Expand sidebar" });
    expect(opened.getAttribute("aria-expanded")).toBe("false");
  });
});
