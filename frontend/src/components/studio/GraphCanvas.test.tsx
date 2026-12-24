import { act, render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const reheat = vi.fn();
const made: { _destructor: ReturnType<typeof vi.fn> }[] = [];
/** Every setting returns the graph again, as in the library. */
function fakeGraph() {
  const graph: Record<string, unknown> = {
    _destructor: vi.fn(), postProcessingComposer: () => null, d3ReheatSimulation: reheat,
    d3Force: (_name: string, force?: unknown) => (force ? new Proxy(graph, handler) : null),
    graphData: (data?: unknown) => (data ? new Proxy(graph, handler) : { nodes: [], links: [] }),
    camera: () => ({ fov: 50, matrixWorld: { elements: [] }, projectionMatrix: { elements: [] } }),
  };
  return new Proxy(graph, handler) as never;
}
const handler: ProxyHandler<Record<string, unknown>> = {
  get: (target, name) => (name in target ? target[name as string] : () => new Proxy(target, handler)),
};
vi.mock("3d-force-graph", () => ({
  default: () => () => {
    const graph = fakeGraph();
    made.push(graph);
    return graph;
  },
}));
vi.mock("three", () => ({ Vector2: class {}, Vector3: class {} }));
vi.mock("three/examples/jsm/postprocessing/UnrealBloomPass.js", () => ({ UnrealBloomPass: class {} }));
vi.mock("@/context/MemoryModeContext", () => ({ useMemoryMode: () => ({ memoryMode: "off" }) }));

import GraphCanvas3D from "./GraphCanvas3D";
import MultiverseCanvas from "./MultiverseCanvas";

const disconnect = vi.fn();
beforeEach(() => {
  made.length = 0;
  disconnect.mockReset();
  reheat.mockReset();
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect = disconnect; });
});

describe.each([
  ["GraphCanvas3D", () => <GraphCanvas3D nodes={[]} edges={[]} />],
  ["MultiverseCanvas", () => <MultiverseCanvas nodes={[]} edges={[]} selectedAgentId={null} swarmFocus={null} highlightedIds={new Set()} />],
])("%s", (_, canvas) => {
  it("stops drawing when the page is left", async () => {
    const { unmount } = render(canvas());
    await waitFor(() => expect(made).toHaveLength(1));
    await act(async () => {});

    unmount();

    expect(made[0]._destructor).toHaveBeenCalledTimes(1);
    expect(disconnect).toHaveBeenCalledTimes(1);
  });

  it("does not start at all if the page was left before the library had loaded", async () => {
    render(canvas()).unmount();
    await new Promise((resolve) => setTimeout(resolve, 20));

    expect(made).toHaveLength(0);
  });
});

it("leaves it to the library to start the simulation, once it has the data", async () => {
  const { rerender } = render(<GraphCanvas3D nodes={[]} edges={[]} />);
  await waitFor(() => expect(made).toHaveLength(1));
  await act(async () => {});

  rerender(<GraphCanvas3D nodes={[{ id: "a", label: "A", type: "CONCEPT" } as never]} edges={[]} />);

  // Started here, the next frame failed with "Cannot read properties of undefined (reading 'tick')".
  expect(reheat).not.toHaveBeenCalled();
});
