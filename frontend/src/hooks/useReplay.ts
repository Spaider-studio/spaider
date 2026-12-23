"use client";

import { useState, useCallback } from "react";
import { getWorkflowRuns, getReplayEvents } from "@/lib/api";
import type { WorkflowRun, ReplayEvent } from "@/lib/types";
import { useLatestRequest } from "./useLatestRequest";

interface UseReplayReturn {
  runs: WorkflowRun[];
  events: ReplayEvent[];
  selectedRun: WorkflowRun | null;
  selectedEvent: ReplayEvent | null;
  loadingRuns: boolean;
  loadingEvents: boolean;
  /** There are older runs that are not loaded yet. */
  more: boolean;
  fetchMore: () => Promise<void>;
  /** The audit store did not answer, so the list holds only what Kafka still has. */
  partial: boolean;
  error: string | null;
  fetchRuns: (agentId?: string) => Promise<void>;
  selectRun: (run: WorkflowRun) => Promise<void>;
  selectEvent: (event: ReplayEvent | null) => void;
  clearSelection: () => void;
}

export function useReplay(): UseReplayReturn {
  const [runs, setRuns] = useState<WorkflowRun[]>([]);
  const [events, setEvents] = useState<ReplayEvent[]>([]);
  const [selectedRun, setSelectedRun] = useState<WorkflowRun | null>(null);
  const [selectedEvent, setSelectedEvent] = useState<ReplayEvent | null>(null);
  const [loadingRuns, setLoadingRuns] = useState(false);
  const [loadingEvents, setLoadingEvents] = useState(false);
  const [partial, setPartial] = useState(false);
  const [next, setNext] = useState<{ agentId?: string; before: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Whichever answer arrives last must not win: only the newest request counts.
  const startRunsRequest = useLatestRequest();
  const startEventsRequest = useLatestRequest();

  const fetchRuns = useCallback(
    async (agentId?: string) => {
      const current = startRunsRequest();
      setLoadingRuns(true);
      setError(null);
      try {
        const data = await getWorkflowRuns(agentId);
        if (!current()) return;
        setRuns(data.runs);
        setPartial(!data.complete);
        setNext(data.next ? { agentId, before: data.next } : null);
      } catch (err) {
        if (!current()) return;
        setError((err as Error).message || "Failed to fetch workflow runs");
        setRuns([]);
        setPartial(false);
        setNext(null);
      } finally {
        if (current()) setLoadingRuns(false);
      }
    },
    [startRunsRequest]
  );

  const fetchMore = useCallback(async () => {
    if (!next) return;
    const current = startRunsRequest();
    setError(null);
    try {
      const data = await getWorkflowRuns(next.agentId, next.before);
      if (!current()) return;
      // A run that went on in the meantime is at the top already.
      setRuns((runs) => [...runs, ...data.runs.filter((run) => !runs.some((one) => one.id === run.id))]);
      setNext(data.next ? { ...next, before: data.next } : null);
    } catch (err) {
      if (current()) setError((err as Error).message || "Failed to fetch older runs");
    }
  }, [next, startRunsRequest]);

  const selectRun = useCallback(
    async (run: WorkflowRun) => {
      const current = startEventsRequest();
      setSelectedRun(run);
      setSelectedEvent(null);
      setEvents([]); // clear immediately so stale events are never visible
      setLoadingEvents(true);
      setError(null);
      try {
        const data = await getReplayEvents(run.id);
        if (current()) setEvents(data.events);
      } catch (err) {
        if (current()) {
          setError((err as Error).message || "Failed to fetch replay events");
          setEvents([]);
        }
      } finally {
        if (current()) setLoadingEvents(false);
      }
    },
    [startEventsRequest]
  );

  const selectEvent = useCallback((event: ReplayEvent | null) => {
    setSelectedEvent(event);
  }, []);

  const clearSelection = useCallback(() => {
    setSelectedRun(null);
    setSelectedEvent(null);
    setEvents([]);
  }, []);

  return {
    runs,
    events,
    selectedRun,
    selectedEvent,
    loadingRuns,
    loadingEvents,
    partial,
    more: next !== null,
    fetchMore,
    error,
    fetchRuns,
    selectRun,
    selectEvent,
    clearSelection,
  };
}
