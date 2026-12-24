"use client";

import { useState } from "react";
import { Button, ErrorNote, reason } from "@/components/shared/ui";
import { evaluateModelVersion, type EvalItem, type ModelVersion } from "@/lib/api";

/** The server refuses fewer: with less, a difference may be chance. */
export const LEAST = 20;

/** One per line, "question | answer", or the JSON file that `spaider finetune evaluate` takes. */
export function readItems(text: string): EvalItem[] {
  const trimmed = text.trim();
  if (trimmed.startsWith("[")) {
    const found: unknown = JSON.parse(trimmed);
    if (!Array.isArray(found) || !found.every((item) => typeof item?.question === "string" && typeof item?.expected === "string")) {
      throw new Error('Every entry needs a "question" and an "expected" answer.');
    }
    return found.map(({ question, expected }) => ({ question, expected }));
  }
  return trimmed.split("\n").filter((line) => line.trim()).map((line, index) => {
    const cut = line.lastIndexOf("|");
    const question = line.slice(0, cut).trim();
    const expected = line.slice(cut + 1).trim();
    if (cut < 0 || !question || !expected) throw new Error(`Line ${index + 1} is not "question | answer".`);
    return { question, expected };
  });
}

export function Metrics({ version }: { version: ModelVersion }) {
  const result = version.eval_result ? (JSON.parse(version.eval_result) as Record<string, number | boolean>) : null;
  if (!result) return null;
  const percent = (value: unknown) => `${Math.round(Number(value) * 100)} %`;
  return (
    <dl className="mt-1 flex flex-wrap gap-x-5 gap-y-1 text-xs">
      {[
        ["Default model", percent(result.base_score)],
        ["Trained model", percent(result.candidate_score)],
        ["Certainty that it is better", percent(result.confidence)],
        ["Questions", String(result.items)],
      ].map(([name, value]) => (
        <div key={name} className="flex gap-1">
          <dt className="text-zinc-400">{name}</dt>
          <dd className="tabular-nums">{value}</dd>
        </div>
      ))}
      <div className={result.passed ? "text-emerald-400" : "text-amber-300"}>
        {result.passed ? "✓ measurably better" : "✗ not measurably better, so it cannot be promoted"}
      </div>
    </dl>
  );
}

export default function Evaluate({ version, onDone }: { version: ModelVersion; onDone: () => void }) {
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  let items: EvalItem[] = [];
  let problem = "";
  try {
    items = text.trim() ? readItems(text) : [];
  } catch (e) {
    problem = reason(e);
  }

  async function run() {
    setBusy(true);
    setError("");
    try {
      await evaluateModelVersion(version.id, items);
      onDone();
    } catch (e) {
      setError(reason(e));
    }
    setBusy(false);
  }

  return (
    <details className="mt-2 rounded border border-white/10 p-3">
      <summary className="cursor-pointer text-sm">Compare it with the default model</summary>
      <p className="my-2 max-w-2xl text-xs text-zinc-400">
        Both models answer the same questions from this knowledge base, and the answers are compared with yours. Use
        questions the training did not see. One per line: <code>Where do we deploy the shop? | Fly.io</code>. At least{" "}
        {LEAST}.
      </p>
      <ErrorNote message={error} />
      <textarea
        aria-label="Questions and answers"
        value={text}
        onChange={(event) => setText(event.target.value)}
        rows={6}
        className="mb-2 w-full rounded border border-white/10 bg-black/30 p-2 font-mono text-xs"
      />
      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={() => void run()} disabled={busy || !!problem || items.length < LEAST}>
          {busy ? "Comparing, this takes minutes…" : "Compare"}
        </Button>
        <span className={`text-xs ${problem ? "text-red-400" : "text-zinc-400"}`}>{problem || `${items.length} of at least ${LEAST}`}</span>
      </div>
    </details>
  );
}
