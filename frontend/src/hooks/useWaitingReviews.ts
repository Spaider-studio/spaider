import { useEffect } from "react";
import { create } from "zustand";
import { countReviews, type WaitingReviews } from "@/lib/api";

const EVERY_MS = 60_000;

interface WaitingState extends WaitingReviews {
  refresh: () => Promise<void>;
}

let pending: Promise<void> | null = null;

/** How many proposals wait for this person, in all their knowledge bases. Shared by the menu and the page. */
export const useWaitingReviews = create<WaitingState>((set) => ({
  waiting: 0,
  knowledge_bases: [],
  refresh: () => {
    pending ??= countReviews()
      .then(({ waiting, knowledge_bases }) => set({ waiting, knowledge_bases }))
      // The last known number is better than none, and the page itself reports errors.
      .catch(() => {})
      .finally(() => {
        pending = null;
      });
    return pending;
  },
}));

/** Keeps the number current while the Studio is visible. For the menu, which is on every page. */
export function useKeepCounting(): number {
  const waiting = useWaitingReviews((state) => state.waiting);
  const refresh = useWaitingReviews((state) => state.refresh);

  useEffect(() => {
    const look = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    look();
    const timer = setInterval(look, EVERY_MS);
    document.addEventListener("visibilitychange", look);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", look);
    };
  }, [refresh]);

  return waiting;
}
