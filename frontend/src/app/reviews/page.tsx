"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import ReviewCard from "@/components/reviews/ReviewCard";
import ReviewSettings from "@/components/reviews/ReviewSettings";
import StillTrue from "@/components/reviews/StillTrue";
import KbPage from "@/components/shared/KbPage";
import { Button, CHOSEN, Empty, ErrorNote, reason } from "@/components/shared/ui";
import { useGraph } from "@/hooks/useGraph";
import { useLatestRequest } from "@/hooks/useLatestRequest";
import { useWaitingReviews } from "@/hooks/useWaitingReviews";
import { getReviewMode, listReviews, type Review, type ReviewList, type ReviewMode } from "@/lib/api";

const LISTS: { id: ReviewList; label: string; empty: string }[] = [
  { id: "open", label: "Waiting", empty: "Nothing is waiting." },
  { id: "decided", label: "Decided", empty: "Nothing was decided yet." },
  { id: "automatic", label: "Replaced without asking", empty: "Nothing was replaced without asking." },
];

function Elsewhere({ agentId }: { agentId: string }) {
  const agents = useGraph((state) => state.agents);
  const setAgentId = useGraph((state) => state.setAgentId);
  const others = useWaitingReviews((state) => state.knowledge_bases).filter((kb) => kb.agent_id !== agentId);
  if (others.length === 0) return null;
  return (
    <p className="mb-4 flex flex-wrap items-center gap-2 text-sm text-quiet">
      Also waiting for you:
      {others.map((kb) => (
        <Button key={kb.agent_id} onClick={() => setAgentId(kb.agent_id)}>
          {agents.find((agent) => agent.id === kb.agent_id)?.name ?? kb.agent_id} ({kb.waiting})
        </Button>
      ))}
    </p>
  );
}

function List({
  agentId,
  shown,
  empty,
  onLoaded,
}: {
  agentId: string;
  shown: ReviewList;
  empty: string;
  onLoaded: (mayDecide: boolean) => void;
}) {
  const [reviews, setReviews] = useState<Review[] | null>(null);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [next, setNext] = useState<string | null>(null);
  const decided = useRef(new Set<string>());
  const start = useLatestRequest();
  const refreshCount = useWaitingReviews((state) => state.refresh);
  const waitingHere = useWaitingReviews(
    (state) => state.knowledge_bases.find((kb) => kb.agent_id === agentId)?.waiting ?? 0
  );

  const load = useCallback(
    (before?: string) => {
      const current = start();
      return listReviews(agentId, shown, before)
        .then((page) => {
          if (!current()) return;
          setReviews((now) => (before ? [...(now ?? []), ...page.reviews] : page.reviews));
          setMore(page.more);
          setError("");
          onLoaded(page.may_decide);
          if (!before) void refreshCount();
        })
        .catch((e) => {
          if (current()) setError(reason(e));
        });
    },
    [agentId, shown, start, onLoaded, refreshCount]
  );

  useEffect(() => {
    void load();
  }, [load]);

  async function again(before?: string) {
    setBusy(true);
    await load(before);
    setBusy(false);
  }

  /** With many waiting, such as notes that somebody brought along, nobody should have to open each one. */
  function goOn(id: string): boolean {
    decided.current.add(id);
    const at = reviews?.findIndex((item) => item.id === id) ?? -1;
    const following = reviews?.slice(at + 1).find((item) => item.actions.length > 0 && !decided.current.has(item.id));
    if (shown !== "open" || !following) return false;
    setNext(following.id);
    return true;
  }

  const seen = (reviews ?? []).filter((item) => item.actions.length > 0).length;
  const news = shown === "open" && reviews !== null && !more && waitingHere > seen;

  return (
    <>
      <ErrorNote message={error} />
      {error && (
        <Button className="mb-3" disabled={busy} onClick={() => void again()}>
          Try again
        </Button>
      )}
      {news && (
        <p role="status" className="mb-3 flex items-center gap-2 text-sm text-warn">
          Something new is waiting.
          <Button disabled={busy} onClick={() => void again()}>
            Show it
          </Button>
        </p>
      )}
      {reviews === null && !error && <Empty>Loading…</Empty>}
      {reviews?.length === 0 && !news && <Empty>{empty}</Empty>}
      <ul className="space-y-3">
        {reviews?.map((review) => (
          // Decided by someone else in the meantime, it starts afresh.
          <ReviewCard
            key={`${review.id} ${review.status}`}
            review={review}
            onChanged={refreshCount}
            isNext={next === review.id}
            onDecided={() => goOn(review.id)}
          />
        ))}
      </ul>
      {more && (
        <Button className="mt-4" disabled={busy} onClick={() => void again(reviews?.at(-1)?.id)}>
          Show older ones
        </Button>
      )}
    </>
  );
}

export function Reviews({ agentId }: { agentId: string }) {
  const [shown, setShown] = useState<ReviewList | "old">("open");
  // Unknown until the first list is there.
  const [mayDecide, setMayDecide] = useState<boolean | null>(null);
  const [mode, setMode] = useState<{ mode: ReviewMode; may_change: boolean } | null>(null);

  useEffect(() => {
    getReviewMode(agentId)
      .then(setMode)
      // The list reports why the server does not answer.
      .catch(() => setMode(null));
  }, [agentId]);

  const list = LISTS.find((item) => item.id === shown);
  const off = shown === "open" && mode?.mode === "off" ? " Reviews are off here, so new statements count at once." : "";

  return (
    <div className="max-w-3xl">
      <p className="mb-4 text-sm text-quiet">
        {mayDecide === false
          ? "What you proposed, and what became of it. Someone with edit rights decides."
          : "Decide what the memory may believe. Until you accept a proposal, no answer, search or export contains it."}
      </p>
      {mode && (
        <ReviewSettings
          agentId={agentId}
          mode={mode.mode}
          mayChange={mode.may_change}
          mayEdit={!!mayDecide}
          onChanged={(next) => setMode({ ...mode, mode: next })}
        />
      )}
      <Elsewhere agentId={agentId} />
      <div role="group" aria-label="Which reviews to show" className="mb-4 flex flex-wrap gap-2">
        {LISTS.map((item) => (
          <Button
            key={item.id}
            aria-pressed={shown === item.id}
            onClick={() => setShown(item.id)}
            className={shown === item.id ? CHOSEN : ""}
          >
            {item.label}
          </Button>
        ))}
        <Button
          aria-pressed={shown === "old"}
          onClick={() => setShown("old")}
          className={shown === "old" ? CHOSEN : ""}
        >
          Still true?
        </Button>
      </div>
      {shown === "old" ? (
        <StillTrue agentId={agentId} />
      ) : (
        <List key={shown} agentId={agentId} shown={shown} empty={list!.empty + off} onLoaded={setMayDecide} />
      )}
    </div>
  );
}

export default function ReviewsPage() {
    const agentId = useGraph((state) => state.agentId);
  const waiting = useWaitingReviews((state) => state.knowledge_bases.find((kb) => kb.agent_id === agentId)?.waiting ?? 0);
  const title = waiting === 0 ? "Reviews" : waiting === 1 ? "1 review waits for you" : `${waiting} reviews wait for you`;
  return <KbPage title={title}>{(agentId) => <Reviews key={agentId} agentId={agentId} />}</KbPage>;
}
