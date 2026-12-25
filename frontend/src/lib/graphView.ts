/**
 * What both views of a graph share: which part of the picture is free, how to get everything into it,
 * and which names can be written without covering each other.
 */

/** What panels cover at each side, in pixels. */
export interface Inset {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

export const NOTHING_COVERED: Inset = { left: 0, right: 0, top: 0, bottom: 0 };

/** Room for a node and its name at the border. */
const PADDING = 48;
/** More names than this are a wall of text. */
export const MOST_NAMES = 60;
const LONGEST_NAME = 28;

type Point = { x: number; y: number };

/** A node as the graph libraries hold it. It has a place once the layout has begun. */
export interface DrawnNode {
  id: string;
  type: string;
  label: string;
  x?: number;
  y?: number;
  z?: number;
  __color: string;
  __size: number;
  /** Something else is highlighted. */
  __dimmed: boolean;
}

export const hasPlace = (node: DrawnNode): node is DrawnNode & Point & { z: number } => node.x !== undefined;

function freeHalf(size: number, before: number, after: number): number {
  return Math.max((size - before - after) / 2 - PADDING, 20);
}

/** How far the middle of the free part is from the middle of the picture. */
export function shift(inset: Inset): Point {
  return { x: (inset.left - inset.right) / 2, y: (inset.top - inset.bottom) / 2 };
}

/**
 * How far away a camera has to be to see all points.
 *
 * The points are relative to what it looks at, seen from it: `x` to the right, `y` up, `z` towards it.
 * `focal` is the height of the picture divided by twice the tangent of half the field of view.
 */
export function cameraDistance(
  points: (Point & { z: number })[], focal: number, width: number, height: number, inset: Inset
): number {
  const across = freeHalf(width, inset.left, inset.right) / focal;
  const up = freeHalf(height, inset.top, inset.bottom) / focal;
  return points.reduce(
    (far, { x, y, z }) => Math.max(far, z + Math.max(Math.abs(x) / across, Math.abs(y) / up)), 60
  );
}

/** Zoom and middle for the flat view. */
export function flatFit(points: Point[], width: number, height: number, inset: Inset): Point & { zoom: number } {
  const [xs, ys] = [points.map((point) => point.x), points.map((point) => point.y)];
  const [left, right, top, bottom] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const zoom = Math.min(
    (2 * freeHalf(width, inset.left, inset.right)) / Math.max(right - left, 1),
    (2 * freeHalf(height, inset.top, inset.bottom)) / Math.max(bottom - top, 1),
    4
  );
  const { x, y } = shift(inset);
  return { x: (left + right) / 2 - x / zoom, y: (top + bottom) / 2 - y / zoom, zoom };
}

/** Pulls every node a little to the middle, so that groups without a connection do not drift apart. */
export function gather(strength: number) {
  type Moving = { x: number; y: number; z?: number; vx: number; vy: number; vz?: number };
  let nodes: Moving[] = [];
  const force = (alpha: number) => {
    for (const node of nodes) {
      node.vx -= node.x * strength * alpha;
      node.vy -= node.y * strength * alpha;
      if (node.z !== undefined && node.vz !== undefined) node.vz -= node.z * strength * alpha;
    }
  };
  force.initialize = (all: Moving[]) => {
    nodes = all;
  };
  return force;
}

/** A node on the screen. `radius` in pixels. */
export interface Placed extends Point {
  id: string;
  type: string;
  label: string;
  radius: number;
}

export interface Name {
  id: string;
  text: string;
  /** Left and top of the text. */
  x: number;
  y: number;
}

/** A fact is a whole sentence. That is what hovering and clicking are for. */
const SENTENCES = new Set(["FACT", "LESSON"]);
const LINE = 14;

const isFree = ({ x, y }: Point, width: number, height: number, inset: Inset) =>
  x >= inset.left && x <= width - inset.right && y >= inset.top && y <= height - inset.bottom;

export const countInView = (nodes: Placed[], width: number, height: number, inset: Inset) =>
  nodes.filter((node) => isFree(node, width, height, inset)).length;

/** The names to write, those of the largest nodes first, and none over another. */
export function chooseNames(
  nodes: Placed[], measure: (text: string) => number, width: number, height: number, inset: Inset
): Name[] {
  const wanted = nodes
    .filter((node) => node.label && !SENTENCES.has(node.type) && isFree(node, width, height, inset))
    .sort((a, b) => b.radius - a.radius || a.id.localeCompare(b.id))
    .slice(0, MOST_NAMES);
  const written: (Name & { width: number })[] = [];
  for (const node of wanted) {
    const text = node.label.length > LONGEST_NAME ? `${node.label.slice(0, LONGEST_NAME - 1).trimEnd()}…` : node.label;
    const size = measure(text);
    const x = Math.min(Math.max(node.x - size / 2, inset.left + 4), width - inset.right - size - 4);
    // Below the node, or above it if there is something already.
    for (const y of [node.y + node.radius + 3, node.y - node.radius - LINE - 3]) {
      const free = written.every(
        (other) => x + size + 4 <= other.x || other.x + other.width + 4 <= x || y + LINE <= other.y || other.y + LINE <= y
      );
      if (free && y >= inset.top && y + LINE <= height - inset.bottom) {
        written.push({ id: node.id, text, x, y, width: size });
        break;
      }
    }
  }
  return written.map(({ id, text, x, y }) => ({ id, text, x, y }));
}

/** Writes names over a canvas, without React, because they move with every frame. */
export class NameLayer {
  private readonly shown = new Map<string, HTMLSpanElement>();
  private readonly widths = new Map<string, number>();
  private readonly pen = document.createElement("canvas").getContext("2d");

  constructor(private readonly layer: HTMLElement) {
    if (this.pen) this.pen.font = `500 11px ${getComputedStyle(layer).fontFamily}`;
  }

  private measure = (text: string) => {
    let width = this.widths.get(text);
    if (width === undefined) {
      width = this.pen?.measureText(text).width ?? text.length * 6;
      this.widths.set(text, width);
    }
    return width;
  };

  draw(nodes: Placed[], width: number, height: number, inset: Inset) {
    const names = chooseNames(nodes, this.measure, width, height, inset);
    const keep = new Set(names.map((name) => name.id));
    for (const [id, element] of this.shown) {
      if (!keep.has(id)) {
        element.remove();
        this.shown.delete(id);
      }
    }
    for (const { id, text, x, y } of names) {
      let element = this.shown.get(id);
      if (!element) {
        element = document.createElement("span");
        this.layer.append(element);
        this.shown.set(id, element);
      }
      if (element.textContent !== text) element.textContent = text;
      element.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
    }
    this.layer.dataset.nodes = String(nodes.length);
    this.layer.dataset.inView = String(countInView(nodes, width, height, inset));
  }
}
