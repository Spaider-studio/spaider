import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({
  addToGroup: vi.fn(), createGroup: vi.fn(), deleteGroup: vi.fn(), listGroups: vi.fn(), listPrincipals: vi.fn(), removeFromGroup: vi.fn(),
}));

import { addToGroup, createGroup, deleteGroup, listGroups, listPrincipals, removeFromGroup } from "@/lib/api";
import Groups from "./Groups";

beforeEach(() => {
  vi.clearAllMocks();
  for (const call of [addToGroup, createGroup, deleteGroup, removeFromGroup]) vi.mocked(call).mockResolvedValue({} as never);
  vi.mocked(listGroups).mockResolvedValue([{ id: "g1", name: "Backend", members: [{ id: "p1", name: "Ana" }], knowledge_bases: 2 }]);
  vi.mocked(listPrincipals).mockResolvedValue([
    { id: "p1", name: "Ana", kind: "user", org_role: "member", clearance_level: 1, disabled: false },
    { id: "p2", name: "Ben", kind: "user", org_role: "member", clearance_level: 1, disabled: false },
    { id: "p3", name: "Gone", kind: "user", org_role: "member", clearance_level: 1, disabled: true },
  ]);
});

it("shows groups, and changes who is in them", async () => {
  const changed = vi.fn();
  render(<Groups added={0} onChanged={changed} />);

  expect(await screen.findByText("roles on 2 knowledge bases")).toBeTruthy();
  const select = screen.getByLabelText("Add someone to Backend");
  expect([...select.querySelectorAll("option")].map((option) => option.textContent)).toEqual(["Add someone…", "Ben"]);
  fireEvent.change(select, { target: { value: "p2" } });
  await waitFor(() => expect(addToGroup).toHaveBeenCalledWith("g1", "p2"));
  fireEvent.click(screen.getByLabelText("Remove Ana from Backend"));
  await waitFor(() => expect(removeFromGroup).toHaveBeenCalledWith("g1", "p1"));
  await waitFor(() => expect(changed).toHaveBeenCalledTimes(2));
});

it("creates one, and asks before one is deleted", async () => {
  render(<Groups added={0} onChanged={() => {}} />);

  fireEvent.change(await screen.findByLabelText("New group"), { target: { value: " Design " } });
  fireEvent.click(screen.getByRole("button", { name: "Create" }));
  await waitFor(() => expect(createGroup).toHaveBeenCalledWith("Design"));

  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect((await screen.findByRole("dialog")).textContent).toContain("Delete the group Backend?");
  expect(deleteGroup).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(deleteGroup).toHaveBeenCalledWith("g1"));
});
