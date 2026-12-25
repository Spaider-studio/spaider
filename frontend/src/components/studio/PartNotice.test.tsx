import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import PartNotice from "./PartNotice";

const text = (overview: boolean, filtering: boolean) =>
  render(<PartNotice loaded={2000} total={5190} overview={overview} filtering={filtering} />).container.textContent;

it("says how much is loaded, and points to a view that exists", () => {
  expect(text(false, false)).toBe("2,000 of 5,190 things are loaded. The cluster view covers all of them.");
  // All knowledge bases together have no cluster view.
  expect(text(true, false)).toBe("2,000 of 5,190 things are loaded. Choose a knowledge base to see more of it.");
});

it("warns that a search does not cover the rest", () => {
  expect(text(false, true)).toContain("Search and filters cover only those.");
});
