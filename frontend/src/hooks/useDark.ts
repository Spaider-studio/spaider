import { useSyncExternalStore } from "react";

const DARK = "(prefers-color-scheme: dark)";

function onChange(changed: () => void) {
  const query = window.matchMedia?.(DARK);
  query?.addEventListener("change", changed);
  return () => query?.removeEventListener("change", changed);
}

/** Whether the device is set to dark. Only the canvases need it, everything else follows by itself. */
export const useDark = () =>
  useSyncExternalStore(onChange, () => !!window.matchMedia?.(DARK)?.matches, () => false);
