"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useMe } from "@/hooks/useAccess";
import { useGraph } from "@/hooks/useGraph";
import { nextPage, signIn, SignInError } from "@/lib/auth";

const DOCS = "https://github.com/Spaider-studio/spaider/blob/main/docs/studio.md";
const CODE = "rounded bg-black/40 px-1.5 py-0.5 font-mono text-[13px] text-zinc-200";

export default function LoginPage() {
  const router = useRouter();
  const [key, setKey] = useState("");
  const [error, setError] = useState<SignInError | null>(null);
  const [busy, setBusy] = useState(false);
  const opened = useRef(false);
  const field = useRef<HTMLInputElement>(null);

  async function enter(proof: { api_key: string } | { code: string }) {
    setBusy(true);
    setError(null);
    try {
      await signIn(proof);
      // Nothing of whoever was signed in before may stay on the page.
      useMe.getState().forget();
      useGraph.setState({ agents: [], agentsLoaded: false, agentId: null });
      router.replace(nextPage(window.location.search));
    } catch (e) {
      setError(e instanceof SignInError ? e : new SignInError("unreachable", "Something went wrong."));
      setBusy(false);
    }
  }

  useEffect(() => {
    // Pasted, or filled in by a password manager, before this page's scripts were there to notice.
    if (field.current?.value) setKey(field.current.value);
  }, []);

  useEffect(() => {
    // `spaider studio` opens this page with a code that works once. It goes out of the address at once.
    const code = new URLSearchParams(window.location.hash.slice(1)).get("code");
    if (!code || opened.current) return;
    opened.current = true;
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    void enter({ code });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, when the page opens
  }, []);

  return (
    <main className="flex min-h-screen items-center justify-center bg-[#0A0A0F] p-4">
      <div className="w-full max-w-sm rounded-lg border border-white/10 bg-white/5 p-6">
        <h1 className="mb-3 text-lg font-semibold">Sign in to SpAIder</h1>
        <p className="mb-1 text-sm text-zinc-300">In a terminal on this computer, run</p>
        <p className="mb-4 text-sm">
          <code className={CODE}>spaider studio</code>
          <span className="text-zinc-400"> and this page opens signed in.</span>
        </p>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void enter({ api_key: key.trim() });
          }}
          className="border-t border-white/10 pt-4"
        >
          <label htmlFor="api-key" className="mb-1 block text-sm text-zinc-300">
            Or paste your API key
          </label>
          <input
            id="api-key"
            ref={field}
            type="password"
            autoComplete="off"
            value={key}
            onChange={(event) => setKey(event.target.value)}
            aria-describedby="api-key-help"
            className="mb-2 w-full rounded border border-white/10 bg-black/30 px-3 py-2 text-sm"
          />
          <p id="api-key-help" className="mb-3 text-xs text-zinc-400">
            It starts with <code>sk-</code>. Whoever set up this server gave it to you when they added you. It is not
            kept in the browser.
          </p>
          {error && (
            <div role="alert" className="mb-3 text-sm text-red-400">
              <p>{error.message}</p>
              {error.why === "unreachable" && (
                <p className="mt-1 text-zinc-300">
                  See if it runs with <code className={CODE}>spaider status</code>, and start it with{" "}
                  <code className={CODE}>spaider up</code>.
                </p>
              )}
            </div>
          )}
          <button
            type="submit"
            disabled={busy || !key.trim()}
            className="w-full rounded bg-blue-600 px-3 py-2 text-sm font-medium disabled:opacity-50"
          >
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
        <a href={DOCS} target="_blank" rel="noreferrer" className="mt-4 inline-block text-xs text-zinc-400 underline">
          More about signing in
        </a>
      </div>
    </main>
  );
}
