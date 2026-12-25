/** Colors for the canvases. They cannot read the names in globals.css, so these are looked up for them. */

/** Turns "var(--main)" into what it stands for right now, "#22666a". */
export function paint(color: string): string {
  const name = /^var\((--[\w-]+)\)$/.exec(color)?.[1];
  return name ? getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#808080" : color;
}

/** The same, `opacity` from 0 to 1. */
export function paintFaint(color: string, opacity: number): string {
  const hex = paint(color).slice(1);
  const [r, g, b] = [0, 2, 4].map((at) => parseInt(hex.slice(at, at + 2), 16));
  return `rgba(${r},${g},${b},${opacity})`;
}

/** A light wash of a color, for a surface or a border. */
export const wash = (color: string, percent: number) => `color-mix(in srgb, ${color} ${percent}%, transparent)`;
