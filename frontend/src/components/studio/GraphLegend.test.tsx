import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import GraphLegend from "./GraphLegend";

const nodes = (...types: string[]) => types.map((type, id) => ({ id: String(id), label: type, type, properties: {} }) as never);

it("names the colors that occur, once each, with those without a color of their own at the end", () => {
  render(<GraphLegend is3D nodes={nodes("SERVICE", "TOOL", "SERVICE", "FACT", "FACT", "FACT", "PERSON", "agent_core")} />);
  expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual(["Fact", "Person", "Other"]);
  expect(screen.queryByText(/Drag to turn/)).not.toBeNull();
});

it("is not there without a graph", () => {
  const { container } = render(<GraphLegend is3D={false} nodes={[]} />);
  expect(container.innerHTML).toBe("");
});
