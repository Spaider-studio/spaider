import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import type { GraphNode } from "@/lib/types";
import FilterBar, { applyFilters, NO_FILTERS, typesOf } from "./FilterBar";

const node = (label: string, type: string) => ({ id: label, label, type, properties: {} }) as unknown as GraphNode;
const NODES = [node("fact: Ana leads Zephyr", "FACT"), node("Zephyr", "ORGANIZATION"), node("Rover 7", "robot_arm"), node("Alpha", "agent_core")];

function Harness() {
  const [filters, setFilters] = useState(NO_FILTERS);
  return (
    <>
      <FilterBar types={typesOf(NODES)} filters={filters} onChange={setFilters} />
      <output>{applyFilters(NODES, filters).map((item) => item.label).join("|")}</output>
    </>
  );
}
const shown = () => screen.getByRole("status").textContent;

describe("FilterBar", () => {
  it("finds facts and types nobody listed in advance", () => {
    render(<Harness />);

    fireEvent.change(screen.getByLabelText("Find by name"), { target: { value: "fact: ana" } });
    expect(shown()).toBe("fact: Ana leads Zephyr");
    fireEvent.change(screen.getByLabelText("Find by name"), { target: { value: "ROVER" } });
    expect(shown()).toBe("Rover 7");
  });

  it("offers the types in the data, without the drawn dots of knowledge bases", () => {
    render(<Harness />);

    expect(screen.getAllByRole("button").map((button) => button.textContent)).toEqual(["FACT", "ORGANIZATION", "robot_arm"]);
  });

  it("hides only the type that was switched off, and Reset brings it back", () => {
    render(<Harness />);
    expect(screen.queryByRole("button", { name: "Reset" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "ORGANIZATION" }));
    expect(shown()).toBe("fact: Ana leads Zephyr|Rover 7|Alpha");
    expect(screen.getByRole("button", { name: "ORGANIZATION" }).getAttribute("aria-pressed")).toBe("false");

    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(shown()).toBe("fact: Ana leads Zephyr|Zephyr|Rover 7|Alpha");
  });
});
