import { describe, expect, it } from "vitest";
import { cameraDistance, chooseNames, countInView, flatFit, gather, MOST_NAMES, shift, type Placed } from "./graphView";
import { agentColor, graphColor } from "./utils";

const [width, height] = [1280, 800];
const covered = { left: 285, right: 0, top: 40, bottom: 64 };
const free = ({ x, y }: { x: number; y: number }) => x >= covered.left && x <= width && y >= covered.top && y <= height - covered.bottom;

describe("fitting", () => {
  const points = [[-300, 20, 40], [250, -90, -200], [10, 180, 130], [90, -160, 60], [0, 0, 220]].map(([x, y, z]) => ({ x, y, z }));

  it("puts the camera where it sees every node in the part that no panel covers, and no further away than needed", () => {
    const focal = height / 2 / Math.tan((25 * Math.PI) / 180);
    const distance = cameraDistance(points, focal, width, height, covered);
    const middle = { x: width / 2 + shift(covered).x, y: height / 2 + shift(covered).y };
    const seen = (away: number) => points.map(({ x, y, z }) => ({ x: middle.x + (focal * x) / (away - z), y: middle.y - (focal * y) / (away - z) }));

    expect(seen(distance).every(free)).toBe(true);
    expect(seen(distance * 0.8).every(free)).toBe(false);
  });

  it("does the same for the flat view, and does not blow up a small graph", () => {
    const { x, y, zoom } = flatFit(points, width, height, covered);
    const seen = points.map((point) => ({ x: width / 2 + (point.x - x) * zoom, y: height / 2 + (point.y - y) * zoom }));
    expect(seen.every(free)).toBe(true);
    expect(flatFit([{ x: 5, y: 5 }], width, height, covered).zoom).toBe(4);
  });

  it("pulls groups without a connection towards the middle", () => {
    const node = { x: 100, y: -50, vx: 0, vy: 0 };
    const force = gather(0.1);
    force.initialize([node]);
    force(1);
    expect(node).toMatchObject({ vx: -10, vy: 5 });
  });
});

describe("names", () => {
  const node = (id: string, x: number, y: number, more: Partial<Placed> = {}): Placed => ({ id, type: "PERSON", label: `Name ${id}`, x, y, radius: 6, ...more });
  const measure = (text: string) => text.length * 6;
  const names = (nodes: Placed[]) => chooseNames(nodes, measure, width, height, covered);

  it("are those of things, shortened, and not the sentences of facts", () => {
    const written = names([node("a", 500, 200), node("f", 700, 300, { type: "FACT", label: "The shop runs on Fly.io." }), node("long", 800, 500, { label: "The committee for very long names of things" })]);
    expect(written.map((name) => name.text)).toEqual(["Name a", "The committee for very long…"]);
  });

  it("never lie over each other, and the larger node gets its name first", () => {
    const crowd = Array.from({ length: 200 }, (_, i) => node(String(i), 300 + (i * 37) % 900, 60 + (i * 53) % 640, { radius: 4 + (i % 7) }));
    const written = names([...crowd, node("small", 600, 400, { radius: 3 }), node("big", 602, 401, { radius: 20 })]);
    expect(written.length).toBeGreaterThan(20);
    expect(written.length).toBeLessThanOrEqual(MOST_NAMES);
    expect(written.map((name) => name.id)).toContain("big");
    for (const [i, a] of written.entries()) {
      for (const b of written.slice(i + 1)) {
        const apart = a.x + measure(a.text) <= b.x || b.x + measure(b.text) <= a.x || a.y + 14 <= b.y || b.y + 14 <= a.y;
        expect(apart, `${a.text} and ${b.text}`).toBe(true);
      }
    }
  });

  it("are only written where one can see them", () => {
    const nodes = [node("hidden", 100, 300), node("above", 600, 20), node("seen", 290, 300)];
    expect(names(nodes).map((name) => [name.id, name.x >= covered.left])).toEqual([["seen", true]]);
    expect(countInView(nodes, width, height, covered)).toBe(1);
  });
});

it("a node has one color, in every view and in the legend", () => {
  expect(graphColor({ type: "PRODUCT", properties: {} })).toBe("var(--type-product)");
  expect(graphColor({ type: "CLUSTER", properties: { original_type: "PRODUCT" } })).toBe("var(--type-product)");
  expect(graphColor({ type: "WHATEVER" as never, properties: {} })).toBe("var(--type-other)");
  expect(graphColor({ type: "agent_core" as never, properties: {}, agent_id: "kb-1" })).toBe(agentColor("kb-1"));
});
