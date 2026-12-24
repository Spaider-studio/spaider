"use client";

import { useState } from "react";
import { Button, ErrorNote, reason } from "@/components/shared/ui";
import { createKpr, recall, type Hit } from "@/lib/api";

const FIELD = "rounded border border-white/10 bg-black/30 px-2 py-1 text-sm";

/** Look for something in another knowledge base, tick it, and propose it here. */
export default function ProposeKnowledge({
  target,
  sources,
  onCreated,
}: {
  target: { id: string; name: string };
  sources: { id: string; name: string }[];
  onCreated: () => void;
}) {
  const [source, setSource] = useState("");
  const [words, setWords] = useState("");
  const [hits, setHits] = useState<Hit[] | null>(null);
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const [title, setTitle] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(reason(e));
    }
    setBusy(false);
  }

  const search = () =>
    run(async () => {
      // A note that no model has read yet has nothing that could be copied.
      setHits((await recall(source, words.trim())).filter((hit) => hit.type === "node"));
    });

  const propose = () =>
    run(async () => {
      await createKpr({ source_kb: source, target_kb: target.id, node_ids: Object.keys(chosen), title: title.trim() });
      setHits(null);
      setChosen({});
      setTitle("");
      setWords("");
      onCreated();
    });

  const picked = Object.entries(chosen);
  return (
    <details className="mb-3 rounded border border-white/10 p-3 text-sm">
      <summary className="cursor-pointer font-medium">Propose knowledge from another knowledge base</summary>
      <div className="mt-3">
        <ErrorNote message={error} />
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void search();
          }}
        >
          <label className="flex min-w-40 flex-1 flex-col gap-1 text-xs text-zinc-400">
            Copy from
            <select
              value={source}
              onChange={(event) => {
                setSource(event.target.value);
                setHits(null);
                setChosen({});
              }}
              className={FIELD}
            >
              <option value="">{sources.length ? "Choose a knowledge base…" : "There is no other one you can read"}</option>
              {sources.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          <label className="flex min-w-40 flex-1 flex-col gap-1 text-xs text-zinc-400">
            What about?
            <input value={words} onChange={(event) => setWords(event.target.value)} placeholder="deploying the shop" className={FIELD} />
          </label>
          <Button type="submit" disabled={busy || !source || !words.trim()} className="!py-1.5">
            Search
          </Button>
        </form>
        {hits?.length === 0 && <p className="mt-3 text-zinc-400">Nothing stored there fits this.</p>}
        {!!hits?.length && (
          <ul className="mt-3 grid gap-1">
            {hits.map((hit) => (
              <li key={hit.id}>
                <label className="flex items-start gap-2">
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={hit.id in chosen}
                    onChange={(event) =>
                      setChosen((before) => {
                        const next = { ...before };
                        if (event.target.checked) next[hit.id] = hit.text;
                        else delete next[hit.id];
                        return next;
                      })
                    }
                  />
                  <span className="min-w-0 break-words">{hit.text}</span>
                </label>
              </li>
            ))}
          </ul>
        )}
        {picked.length > 0 && (
          <form
            className="mt-3 flex flex-wrap items-end gap-2 border-t border-white/10 pt-3"
            onSubmit={(event) => {
              event.preventDefault();
              void propose();
            }}
          >
            <label className="flex min-w-48 flex-1 flex-col gap-1 text-xs text-zinc-400">
              Title of the proposal
              <input value={title} onChange={(event) => setTitle(event.target.value)} maxLength={200} className={FIELD} />
            </label>
            <Button type="submit" disabled={busy || !title.trim()} className="!py-1.5">
              Propose {picked.length} for {target.name}
            </Button>
          </form>
        )}
      </div>
    </details>
  );
}
