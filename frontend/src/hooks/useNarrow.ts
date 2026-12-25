import { useSyncExternalStore } from "react";

const NARROW = "(max-width: 767px)";

function onWidthChange(changed: () => void) {
  const query = window.matchMedia?.(NARROW);
  query?.addEventListener("change", changed);
  return () => query?.removeEventListener("change", changed);
}

/** Whether the window is as narrow as a phone. */
export const useNarrow = () =>
  useSyncExternalStore(onWidthChange, () => !!window.matchMedia?.(NARROW)?.matches, () => false);
