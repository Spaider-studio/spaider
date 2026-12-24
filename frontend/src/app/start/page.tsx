"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Check, Copy } from "lucide-react";
import KbPage from "@/components/shared/KbPage";
import { Button, ErrorNote, reason } from "@/components/shared/ui";
import { useKbMay } from "@/hooks/useAccess";
import { getGraphStats, getReviewMode, listMembers, listReviews, setReviewMode, type ReviewMode } from "@/lib/api";

const LOOK_EVERY_MS = 4_000;
const SENTENCE = "Remember that we deploy the shop with Fly.io.";
const CLIENTS: Record<string, string> = {
  "claude-code": "Claude Code", "claude-desktop": "Claude Desktop", codex: "Codex", cursor: "Cursor", gemini: "Gemini CLI",
  opencode: "opencode", vscode: "VS Code", windsurf: "Windsurf", zed: "Zed",
};

interface Progress {
  /** Clients that have a key. Null if the person may not see who has one. */
  clients: string[] | null;
  known: boolean;
  waiting: number;
  decided: boolean;
  mode: ReviewMode;
}

function CopyLine({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <span className="my-2 flex w-fit max-w-full items-center gap-2 rounded bg-black/40 px-3 py-2 font-mono text-[13px] text-zinc-200">
      <span className="min-w-0 break-words">{text}</span>
      <button
        aria-label={`Copy: ${text}`}
        className="shrink-0 rounded p-1 text-zinc-400 hover:text-white"
        onClick={() => {
          void navigator.clipboard?.writeText(text).then(() => setCopied(true));
        }}
      >
        {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
      </button>
    </span>
  );
}

function Step({ number, title, done, children }: { number: number; title: string; done: boolean; children: React.ReactNode }) {
  return (
    <li className="flex gap-4 border-t border-white/10 py-5 first:border-t-0">
      <span
        className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-sm ${
          done ? "bg-emerald-500/20 text-emerald-300" : "bg-white/10 text-zinc-200"
        }`}
      >
        {done ? <Check className="h-4 w-4" aria-label="Done" /> : number}
      </span>
      <div className="min-w-0 text-sm text-zinc-400">
        <h2 className="mb-1 text-base font-medium text-zinc-100">{title}</h2>
        {children}
      </div>
    </li>
  );
}

export function Start({ agentId }: { agentId: string }) {
  const [now, setNow] = useState<Progress | null>(null);
  const [error, setError] = useState("");
  const steward = useKbMay("kb.manage", agentId);

  const look = useCallback(async () => {
    try {
      const [stats, open, decided, mode, members] = await Promise.all([
        getGraphStats(agentId), listReviews(agentId, "open"), listReviews(agentId, "decided"), getReviewMode(agentId),
        steward ? listMembers(agentId) : null,
      ]);
      const names = members?.filter((one) => one.kind === "service_account" && one.name?.startsWith("mcp-"));
      setNow({
        clients: names?.map((one) => one.name!.slice(4)).map((id) => CLIENTS[id] ?? id) ?? null,
        known: stats.node_count > 0,
        waiting: open.reviews.length,
        decided: decided.reviews.length > 0,
        mode: mode.mode,
      });
      setError("");
    } catch (e) {
      setError(reason(e));
    }
  }, [agentId, steward]);

  useEffect(() => {
    if (steward === undefined) return;
    const visible = () => document.visibilityState === "visible" && void look();
    visible();
    const timer = setInterval(visible, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [look, steward]);

  async function approveFirst() {
    try {
      await setReviewMode(agentId, "contributors");
      await look();
    } catch (e) {
      setError(reason(e));
    }
  }

  const written = !!now && (now.known || now.waiting > 0 || now.decided);

  return (
    <div className="max-w-2xl">
      <p className="mb-2 text-sm text-zinc-400">
        Your agents write down what they learn, and you decide what counts. Three steps, and this page follows along.
      </p>
      <ErrorNote message={error} />
      <ol>
        <Step number={1} title="Connect an agent" done={!!now?.clients?.length || written}>
          <p>In a terminal, in any folder. Then restart the agent once.</p>
          <CopyLine text="spaider mcp install" />
          <p>
            That is for Claude Code. For another one, name it: <code>--for cursor</code>, <code>--for codex</code>,{" "}
            <code>--for opencode</code>.
          </p>
          {!!now?.clients?.length && <p className="mt-2 text-emerald-300">Has a key: {now.clients.join(", ")}.</p>}
        </Step>
        <Step number={2} title="Tell it one thing worth remembering" done={written}>
          <p>For example:</p>
          <CopyLine text={SENTENCE} />
          {now && !written && <p>Nothing has arrived yet.</p>}
        </Step>
        <Step number={3} title="Decide whether it is true" done={!!now?.decided}>
          {now?.mode === "off" ? (
            <>
              <p>Right now, everything an agent writes counts at once.</p>
              {steward ? (
                <Button className="mt-2" onClick={() => void approveFirst()}>
                  Let me approve it first
                </Button>
              ) : (
                <p className="mt-1">A steward can change that under Reviews.</p>
              )}
            </>
          ) : (
            <p>
              What an agent writes waits for you under{" "}
              <Link href="/reviews" className="underline">
                Reviews
              </Link>
              . Until you accept it, no agent hears it.
            </p>
          )}
          {!!now?.waiting && (
            <Link href="/reviews" className="mt-2 inline-block rounded bg-amber-400 px-3 py-1.5 font-medium text-black">
              {now.waiting === 1 ? "One statement waits for you" : `${now.waiting} statements wait for you`}
            </Link>
          )}
        </Step>
      </ol>
      <p className="border-t border-white/10 pt-4 text-sm text-zinc-400">
        <Link href="/studio" className="underline">
          {written ? "See it in the graph" : "Skip this and open the Studio"}
        </Link>
      </p>
    </div>
  );
}

export default function StartPage() {
  return <KbPage title="First steps">{(agentId) => <Start key={agentId} agentId={agentId} />}</KbPage>;
}
