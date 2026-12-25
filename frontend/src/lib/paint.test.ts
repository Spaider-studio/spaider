import { readFileSync } from "node:fs";
import path from "node:path";
import { afterEach, expect, it } from "vitest";
import { NODE_TYPE_COLORS } from "./constants";
import { paint, paintFaint } from "./paint";

const css = readFileSync(path.resolve(__dirname, "../app/globals.css"), "utf-8");
const [light, dark] = css.slice(0, css.indexOf("@theme")).split("@media (prefers-color-scheme: dark)");
const names = (part: string) => Object.fromEntries([...part.matchAll(/--([\w-]+): (#\w+);/g)].map(([, name, value]) => [name, value]));

afterEach(() => document.documentElement.removeAttribute("style"));

it("has every color in light and in dark", () => {
  expect(Object.keys(names(light)).length).toBeGreaterThan(30);
  expect(Object.keys(names(dark))).toEqual(Object.keys(names(light)));
});

it("has a color for every type, with six digits, as the canvases need it", () => {
  for (const color of Object.values(NODE_TYPE_COLORS)) {
    const name = color.slice("var(--".length, -1);
    expect(names(light)[name], name).toMatch(/^#[0-9A-F]{6}$/);
    expect(names(dark)[name], name).toMatch(/^#[0-9A-F]{6}$/);
  }
});

const luminance = (hex: string) =>
  [0.2126, 0.7152, 0.0722].reduce((sum, weight, at) => {
    const value = parseInt(hex.slice(1 + at * 2, 3 + at * 2), 16) / 255;
    return sum + weight * (value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
  }, 0);
const contrast = (a: string, b: string) => {
  const [low, high] = [luminance(a), luminance(b)].sort((x, y) => x - y);
  return (high + 0.05) / (low + 0.05);
};

it.each([["light", names(light)], ["dark", names(dark)]])("can be read in %s", (_, look) => {
  const pairs = [
    ...["ink", "quiet", "main", "yes", "no", "warn"].flatMap((text) => ["ground", "card", "raised"].map((under) => [text, under])),
    ...["main", "main-strong", "yes", "no", "warn"].map((under) => ["on", under]),
    ["mark-ink", "mark"], ["side-ink", "side"], ["side-ink", "side-sel"], ["side-quiet", "side"],
    ...Object.keys(look).filter((name) => name.startsWith("type-")).flatMap((type) => [[type, "ground"], [type, "card"]]),
  ];
  const unreadable = pairs.filter(([text, under]) => contrast(look[text], look[under]) < 4.5);
  expect(unreadable).toEqual([]);
});

const mix = (a: string, b: string, part: number) =>
  `#${[1, 3, 5].map((at) => Math.round(parseInt(a.slice(at, at + 2), 16) * part + parseInt(b.slice(at, at + 2), 16) * (1 - part)).toString(16).padStart(2, "0")).join("")}`;

it.each([["light", names(light)], ["dark", names(dark)]])("can be read on a wash of itself in %s", (_, look) => {
  for (const text of ["main", "yes", "no", "warn", "quiet"]) {
    for (const under of ["ground", "card"]) {
      expect(contrast(look[text], mix(look[text], look[under], 0.1)), `${text} on ${under}`).toBeGreaterThanOrEqual(4.5);
    }
  }
});

it("looks a name up for a canvas", () => {
  document.documentElement.style.setProperty("--main", "#22666A");
  expect(paint("var(--main)")).toBe("#22666A");
  expect(paint("#123456")).toBe("#123456");
  expect(paintFaint("var(--main)", 0.5)).toBe("rgba(34,102,106,0.5)");
});
