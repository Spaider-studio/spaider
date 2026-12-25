"use client";

import { useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Copy, CheckCircle2, ShieldCheck, AlertTriangle } from "lucide-react";

interface Props {
  open: boolean;
  onClose: () => void;
  title: string;
  apiKey: string;
  /** Name/label of the agent the key belongs to. */
  agentName?: string;
}

export default function KeyRevealDialog({
  open,
  onClose,
  title,
  apiKey,
  agentName,
}: Props) {
  const [copied, setCopied] = useState(false);

  function copy() {
    navigator.clipboard.writeText(apiKey).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }

  // Intentionally: no onOpenChange + no backdrop-close so the user can't
  // accidentally dismiss before copying — this value is only surfaced once.
  return (
    <Dialog.Root open={open}>
      <Dialog.Portal>
        <Dialog.Overlay
          className="fixed inset-0 bg-veil/60 backdrop-blur-sm z-50 data-[state=open]:animate-fade-in"
          onClick={(e) => e.preventDefault()}
        />
        <Dialog.Content
          className="fixed top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 z-50 w-full max-w-lg bg-card border border-line rounded-xl p-6 shadow-2xl data-[state=open]:animate-fade-in"
          onEscapeKeyDown={(e) => e.preventDefault()}
          onPointerDownOutside={(e) => e.preventDefault()}
          onInteractOutside={(e) => e.preventDefault()}
        >
          <div className="flex items-start gap-3 mb-4">
            <div className="flex-shrink-0 w-10 h-10 rounded-full bg-yes/10 flex items-center justify-center">
              <ShieldCheck className="w-5 h-5 text-yes" />
            </div>
            <div className="flex-1 min-w-0">
              <Dialog.Title className="text-base font-semibold text-ink">
                {title}
              </Dialog.Title>
              {agentName && (
                <Dialog.Description className="mt-1 text-sm text-quiet">
                  Agent: <span className="text-ink">{agentName}</span>
                </Dialog.Description>
              )}
            </div>
          </div>

          <div className="mb-4 rounded-lg border border-warn/30 bg-warn/10 p-3 flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 text-warn flex-shrink-0 mt-0.5" />
            <p className="text-xs text-warn leading-relaxed">
              This is the only time this key will be shown. Copy it now and
              store it securely — it cannot be retrieved later.
            </p>
          </div>

          <div className="flex items-center gap-2 bg-ground border border-line rounded-lg p-3 mb-5">
            <code className="flex-1 text-xs text-ink font-mono break-all select-all">
              {apiKey}
            </code>
            <button
              onClick={copy}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-ink bg-raised hover:bg-line border border-line rounded-md transition-colors flex-shrink-0"
            >
              {copied ? (
                <>
                  <CheckCircle2 className="w-3.5 h-3.5 text-yes" />
                  Copied
                </>
              ) : (
                <>
                  <Copy className="w-3.5 h-3.5" />
                  Copy
                </>
              )}
            </button>
          </div>

          <div className="flex justify-end">
            <button
              onClick={onClose}
              className="px-4 py-2 text-sm font-medium text-on bg-main hover:bg-main-strong rounded-lg transition-colors"
            >
              I&apos;ve saved it
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
