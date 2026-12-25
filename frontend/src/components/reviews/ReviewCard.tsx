"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import ConfirmDialog from "@/components/shared/ConfirmDialog";
import { Button, ErrorNote, PRIMARY, reason as messageOf } from "@/components/shared/ui";
import {
  acceptReview,
  getReview,
  keepBothReview,
  rejectReview,
  undoReview,
  type Review,
  type ReviewAction,
} from "@/lib/api";
import { cn, formatAge, formatDate } from "@/lib/utils";

const POLL_MS = 2_000;
const SETTLE_MS = 1000;
// Beyond this, one block of text is lighter for the browser than a list.
const MAX_LISTED = 200;
const BOX = "max-h-80 overflow-y-auto whitespace-pre-wrap rounded border border-line bg-ground p-3 text-sm [overflow-wrap:anywhere]";

const DECIDED: Partial<Record<Review["status"], string>> = {
  accepted: "Accepted",
  rejected: "Rejected",
  reverted: "Taken back",
  kept_both: "Both kept",
  outdated: "Settled by a later change",
  automatic: "Replaced without asking",
};

function When({ at }: { at: string }) {
  return (
    <time dateTime={at} title={formatDate(at)}>
      {formatAge(at)}
    </time>
  );
}

function Statements({ label, texts }: { label: string; texts: string[] }) {
  return (
    // Focusable, so that a long text can be scrolled with the keyboard.
    <div role="group" aria-label={label} tabIndex={0} className={BOX}>
      {texts.length === 1 && texts[0]}
      {texts.length > MAX_LISTED && texts.join("\n")}
      {texts.length > 1 && texts.length <= MAX_LISTED && (
        <ul className="list-disc space-y-1 pl-4">
          {texts.map((text, index) => (
            <li key={index}>{text}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Outcome({ review }: { review: Review }) {
  const { result } = review;
  if (!result) return null;
  const lines: [string, string[] | undefined][] = [
    // The older statement of a dispute is shown already.
    ["No longer current", review.kind === "dispute" || review.kind === "check" ? undefined : result.replaced],
    ["Current again", result.restored],
    ["Left as it is, because it was changed since", result.left_as_is],
    ["Still replaced by a later statement", result.still_replaced],
  ];
  return (
    <>
      {lines.map(([label, texts]) =>
        texts?.length ? (
          <div key={label}>
            <p className="mb-1 text-xs text-quiet">{label}</p>
            <Statements label={label} texts={texts} />
          </div>
        ) : null
      )}
      {!!result.disputes?.length && (
        <p className="text-sm text-warn">
          It contradicts something else. {result.disputes.length === 1 ? "A new dispute is" : `${result.disputes.length} new disputes are`}{" "}
          waiting.
        </p>
      )}
    </>
  );
}

/**
 * One proposal or dispute. It is decided only after it was opened, in full and
 * next to what the memory says now, and offers only what the server allows.
 */
export default function ReviewCard({
  review: listed,
  onChanged,
  isNext = false,
  onDecided,
}: {
  review: Review;
  onChanged: () => void;
  /** Its turn has come: the one before was decided. */
  isNext?: boolean;
  /** Whether another one opens now. */
  onDecided?: () => boolean;
}) {
  const [review, setReview] = useState(listed);
  const [open, setOpen] = useState(false);
  const [complete, setComplete] = useState(false);
  const [busy, setBusy] = useState(false);
  // It opened where the mouse still is. A double click on the one before must not decide this one, unread.
  const [settling, setSettling] = useState(false);
  const [error, setError] = useState("");
  const [replaces, setReplaces] = useState<string[]>([]);
  const [other, setOther] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const [why, setWhy] = useState("");
  const [undoing, setUndoing] = useState(false);
  const id = useId();
  const heading = useRef<HTMLButtonElement>(null);

  const may = (action: ReviewAction) => review.actions.includes(action);
  const dispute = review.kind === "dispute";
  // Someone's approval is being written. An interrupted one can be decided again.
  const writing = review.status === "applying" && review.actions.length === 0;
  const waiting = review.status === "open" || review.status === "applying";
  const outcome =
    review.kind === "check" && review.status === "accepted"
      ? review.result?.kept ? "Still true" : "No longer true"
      : DECIDED[review.status];

  const load = useCallback(async () => {
    const full = await getReview(listed.id);
    setReview(full);
    setComplete(true);
    return full;
  }, [listed.id]);

  useEffect(() => {
    if (!writing) return;
    let stopped = false;
    const timer = setInterval(() => {
      load()
        .then((now) => {
          if (!stopped && now.status !== "applying") onChanged();
        })
        // The next attempt may work, and the approval goes on without us.
        .catch(() => {});
    }, POLL_MS);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [writing, load, onChanged]);

  const read = useCallback(() => {
    setError("");
    load().catch((e) => setError(messageOf(e)));
  }, [load]);

  function toggle() {
    setOpen(!open);
    if (!open && !complete) read();
  }

  useEffect(() => {
    if (!isNext) return;
    setSettling(true);
    const timer = setTimeout(() => setSettling(false), SETTLE_MS);
    setOpen(true);
    read();
    heading.current?.focus();
    return () => clearTimeout(timer);
  }, [isNext, read]);

  async function decide(action: Promise<Review>) {
    const waited = waiting;
    setBusy(true);
    setError("");
    try {
      const decided = await action;
      setReview(decided);
      setComplete(true);
      setRejecting(false);
      setUndoing(false);
      if (waited && decided.status !== "open" && onDecided?.()) setOpen(false);
      // The button that was pressed is gone, and with it the place of a keyboard user.
      else heading.current?.focus();
      if (decided.status !== "applying") onChanged();
    } catch (e) {
      setUndoing(false);
      setError(messageOf(e));
      // Someone else may have been faster.
      await load().catch(() => {});
    } finally {
      setBusy(false);
    }
  }

  const accept = () => {
    const named = other.trim() ? [...replaces, other.trim()] : replaces;
    void decide(acceptReview(review.id, dispute ? [] : named));
  };

  const title = review.erased ? "The text was deleted" : review.statements[0] || "The text is no longer available";
  const more = (review.statement_count ?? review.statements.length) - 1;
  const related = (review.related ?? []).filter((item) => !item.same);

  return (
    <li className={cn("rounded-lg border", open ? "border-transparent bg-card" : "border-line")}>
      <button
        ref={heading}
        onClick={toggle}
        aria-expanded={open}
        aria-controls={`${id}-body`}
        className="block w-full rounded-lg px-4 py-3 text-left hover:bg-ink/5"
      >
        <span className={cn("[overflow-wrap:anywhere]", open && waiting ? "line-clamp-6 text-xl font-bold" : "line-clamp-2 text-base")}>
          <span className={open && waiting ? "marked" : undefined}>{title}</span>
        </span>
        <span className="mt-1 flex flex-wrap gap-x-3 text-xs text-quiet">
          <span className={dispute && waiting ? "text-warn" : undefined}>
            {outcome ?? (writing ? "Being written" : dispute ? "Contradicts an older statement" : "Proposal")}
          </span>
          {!!review.conflicts && waiting && !dispute && <span className="text-warn">contradicts something current</span>}
          {more > 0 && <span>and {more} more</span>}
          <span className="[overflow-wrap:anywhere]">
            written by {review.created_by_name ?? "someone unknown"}, <When at={review.created_at} />
          </span>
          {review.source && <span className="[overflow-wrap:anywhere]">source: {review.source}</span>}
          {review.clearance > 1 && <span>clearance {review.clearance}</span>}
          {review.error && <span className="text-no">could not be written</span>}
        </span>
      </button>

      <div id={`${id}-body`} hidden={!open} className="space-y-3 border-t border-line px-4 py-3">
        <ErrorNote message={error} />
        {!complete && !error && <p className="text-sm text-quiet">Loading…</p>}
        {complete && (
          <>
            {review.erased ? (
              <p className="text-sm text-quiet">The text was deleted. The decision stays on record.</p>
            ) : (
              <div>
                {dispute && <p className="mb-1 text-xs text-quiet">New</p>}
                <Statements label={dispute ? "New statement" : "Proposed text"} texts={review.statements} />
              </div>
            )}
            {!!review.against?.length && (
              <div>
                <p className="mb-1 text-xs text-quiet">{waiting ? "The memory says now" : "Older statement"}</p>
                {review.against.map((text, index) => {
                  const written = review.against_written?.[index];
                  return (
                    <div key={index} className="mb-2">
                      <Statements label="Older statement" texts={[text]} />
                      {written?.at && (
                        <p className="mt-1 text-xs text-quiet [overflow-wrap:anywhere]">
                          written by {written.by_name ?? "someone unknown"}, <When at={written.at} />
                        </p>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {review.error && review.status === "open" && (
              <p role="alert" className="text-sm text-no">
                Nothing was written ({review.error}). Check that the language model can be reached, then accept it again.
              </p>
            )}
            {writing && (
              <p role="status" className="flex items-center gap-2 text-sm text-warn">
                <Loader2 className="h-4 w-4 animate-spin" />
                Being written. The language model is at work, you can leave this page.
              </p>
            )}
            {review.status === "applying" && !writing && (
              <p className="text-sm text-warn">Writing this was interrupted, so it has to be decided again.</p>
            )}
            {!!review.rejected_before && (
              <p className="text-sm text-warn">The same text was rejected before.</p>
            )}
            {review.related?.some((item) => item.same) && (
              <p className="text-sm text-quiet">The memory already says the same.</p>
            )}

            {may("accept") && !dispute && (
              <fieldset className="space-y-2">
                <legend className="text-xs text-quiet">
                  Does it replace something? Tick what is no longer true with it.
                </legend>
                {related.map((item) => (
                  <label key={item.ref} className="flex items-start gap-2 text-sm">
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={replaces.includes(item.ref)}
                      onChange={(event) =>
                        setReplaces((now) =>
                          event.target.checked ? [...now, item.ref] : now.filter((ref) => ref !== item.ref)
                        )
                      }
                    />
                    <span className="[overflow-wrap:anywhere]">
                      <span className={replaces.includes(item.ref) ? "line-through decoration-no decoration-2" : undefined}>{item.text}</span>
                      <span className="block text-xs text-quiet">
                        {item.conflicts && (
                          <span className="text-warn">Contradicts it{item.written_at ? ", " : ""}</span>
                        )}
                        {item.written_at && (
                          <>
                            written by {item.written_by ?? "someone unknown"}, <When at={item.written_at} />
                            {item.approved_at && `, approved by ${item.approved_by ?? "a person"}`}
                          </>
                        )}
                      </span>
                    </span>
                  </label>
                ))}
                <label className="block text-xs text-quiet">
                  {related.length ? "Another sentence, word for word" : "Nothing similar was found. If you know a sentence, enter it word for word"}
                  <input
                    value={other}
                    onChange={(event) => setOther(event.target.value)}
                    className="mt-1 block w-full rounded border border-line bg-ground px-2 py-1 text-sm text-ink"
                  />
                </label>
              </fieldset>
            )}

            {!waiting && (
              <p className="text-sm text-quiet [overflow-wrap:anywhere]">
                {outcome}
                {review.decided_by_name && ` by ${review.decided_by_name}`}
                {review.decided_at && (
                  <>
                    , <When at={review.decided_at} />
                  </>
                )}
                {review.via && review.via !== "studio" && ` (${review.via})`}
                {review.reason && `. Reason: ${review.reason}`}
              </p>
            )}
            <Outcome review={review} />

            {review.actions.length === 0 && review.status === "open" && (
              <p className="text-sm text-quiet">Someone else has to decide this.</p>
            )}
            {rejecting ? (
              <form
                className="space-y-2"
                onSubmit={(event) => {
                  event.preventDefault();
                  void decide(rejectReview(review.id, why.trim()));
                }}
              >
                <label className="block text-xs text-quiet">
                  Reason, shown to whoever wrote it (optional)
                  <input
                    autoFocus
                    maxLength={1000}
                    value={why}
                    onChange={(event) => setWhy(event.target.value)}
                    className="mt-1 block w-full rounded border border-line bg-ground px-2 py-1 text-sm text-ink"
                  />
                </label>
                <div className="flex flex-wrap gap-2">
                  <Button type="submit" disabled={busy}>
                    {dispute ? "Keep the old one" : "Reject"}
                  </Button>
                  <Button type="button" disabled={busy} onClick={() => setRejecting(false)}>
                    Cancel
                  </Button>
                </div>
              </form>
            ) : (
              <div className="flex flex-wrap gap-2">
                {may("accept") && (
                  <Button disabled={busy || settling} onClick={accept} className={PRIMARY}>
                    {dispute ? "Use the new one" : "Accept"}
                  </Button>
                )}
                {may("reject") && (
                  <Button disabled={busy || settling} onClick={() => setRejecting(true)}>
                    {dispute ? "Keep the old one…" : "Reject…"}
                  </Button>
                )}
                {may("keep-both") && (
                  <Button disabled={busy || settling} onClick={() => void decide(keepBothReview(review.id))}>
                    Both are true
                  </Button>
                )}
                {may("revert") && (
                  <Button disabled={busy} onClick={() => setUndoing(true)}>
                    Undo…
                  </Button>
                )}
              </div>
            )}
          </>
        )}
      </div>
      <ConfirmDialog
        open={undoing}
        onOpenChange={setUndoing}
        title="Undo this decision?"
        description={
          dispute
            ? "Both statements are current again, and the dispute waits for a new decision."
            : "What it added is removed, and what it replaced is current again. The proposal is then closed, so it would have to be proposed anew."
        }
        confirmLabel="Undo"
        variant="warning"
        loading={busy}
        onConfirm={() => void decide(undoReview(review.id))}
      />
    </li>
  );
}
