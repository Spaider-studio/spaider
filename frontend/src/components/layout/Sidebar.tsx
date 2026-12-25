"use client";

import { useState, useEffect } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronDown, ChevronLeft, ChevronRight, LogOut, SlidersHorizontal, Wifi, WifiOff } from "lucide-react";
import { useMayAudit, useMe, useOrgMay } from "@/hooks/useAccess";
import ConfirmDialog from "@/components/shared/ConfirmDialog";
import { signOut } from "@/lib/auth";
import { useNarrow } from "@/hooks/useNarrow";
import { useKeepCounting } from "@/hooks/useWaitingReviews";
import { cn } from "@/lib/utils";
import { ADVANCED, isIn, PLACES, type Place } from "./places";

/** Who is signed in, and the way out. */
function Account({ expanded }: { expanded: boolean }) {
  const me = useMe((state) => state.me);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!me) return null;
  async function leave() {
    setBusy(true);
    setFailed(!(await signOut()));
    setBusy(false);
  }
  const name = me.name || (me.kind === "service_account" ? "An app's key" : "Signed in");
  return (
    <div className={cn("border-t border-white/10 px-3 py-2 flex items-center gap-2", !expanded && "justify-center px-0")}>
      {expanded && (
        <span className="min-w-0 flex-1 truncate text-xs text-[#A1A1AA]" title={name}>
          {name}
        </span>
      )}
      <button
        onClick={() => void leave()}
        disabled={busy}
        aria-label={`Sign out ${name}`}
        title="Sign out"
        className="rounded p-1.5 text-[#8B93A3] hover:bg-white/5 hover:text-[#E4E4E7] disabled:opacity-50"
      >
        <LogOut className="h-3.5 w-3.5" />
      </button>
      <ConfirmDialog
        open={failed}
        onOpenChange={setFailed}
        title="Signing out did not work"
        description="The server did not confirm it, so you may still be signed in on this browser. Try again in a moment."
        confirmLabel="Try again"
        cancelLabel="Not now"
        variant="warning"
        loading={busy}
        onConfirm={() => void leave()}
      />
    </div>
  );
}

function Item({ place, expanded, count = 0 }: { place: Place; expanded: boolean; count?: number }) {
  const active = isIn(place, usePathname());
  const { label, icon: Icon, color } = place;
  const mayAudit = useMayAudit();
  // The audit log is for stewards and auditors. Everyone else starts with a page that is not a refusal.
  const start = place.pages.find((page) => page.href !== "/audit" || mayAudit) ?? place.pages[0];
  return (
    <Link
      href={start.href}
      title={!expanded ? label : undefined}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex items-center rounded-lg text-sm font-medium transition-all relative group",
        expanded ? "gap-3 px-3 py-2.5" : "justify-center p-2.5",
        active
          ? "bg-white/5 border border-white/15"
          : "text-[#A1A1AA] hover:text-[#E4E4E7] hover:bg-white/5 border border-transparent"
      )}
      style={active ? { color } : undefined}
    >
      {active && (
        <span className="absolute left-0 top-1/2 -translate-y-1/2 w-0.5 h-5 rounded-full" style={{ background: color }} />
      )}
      <Icon className={cn("flex-shrink-0", expanded ? "w-4 h-4" : "w-5 h-5")} />
      {expanded ? <span>{label}</span> : <span className="sr-only">{label}</span>}
      {count > 0 && (
        <span
          className={cn(
            "rounded-full bg-amber-400 text-black font-semibold leading-none tabular-nums",
            expanded ? "ml-auto px-1.5 py-1 text-[11px]" : "absolute right-0.5 top-0.5 px-1 py-0.5 text-[10px]"
          )}
        >
          <span aria-hidden="true">{count > 99 ? "99+" : count}</span>
          <span className="sr-only">, {count} waiting for you</span>
        </span>
      )}
    </Link>
  );
}

export default function Sidebar() {
  // On a phone the open menu would leave no room for the page.
  const narrow = useNarrow();
  const [chosen, setChosen] = useState<boolean | null>(null);
  const expanded = chosen ?? !narrow;
  const [connected, setConnected] = useState<boolean | null>(null);
  const pathname = usePathname();
  const waiting = useKeepCounting();
  // The overview of everything is for administrators, so nobody else is sent to a refusal.
  const overview = useOrgMay("org.admin");
  const [more, setMore] = useState<boolean | null>(null);
  const showMore = more ?? ADVANCED.some((place) => isIn(place, pathname));

  useEffect(() => {
    async function checkHealth() {
      try {
        // The Studio's own route, which asks the API server-side. Calling the API
        // from the browser needed a fixed host and port and a CORS entry.
        const res = await fetch("/api/health", {
          signal: AbortSignal.timeout(3000),
        });
        setConnected(res.ok);
      } catch {
        setConnected(false);
      }
    }
    checkHealth();
    const interval = setInterval(checkHealth, 30000);
    return () => clearInterval(interval);
  }, []);

  return (
    <aside
      className={cn(
        "flex flex-col bg-black/50 backdrop-blur-md border-r border-white/10 h-full transition-all duration-300 relative flex-shrink-0",
        expanded ? "w-56" : "w-16"
      )}
    >
      {/* Logo */}
      <div
        className={cn(
          "flex items-center gap-3 px-4 py-5 border-b border-white/10",
          !expanded && "justify-center px-0"
        )}
      >
        {/* Spider web SVG */}
        <svg
          viewBox="0 0 24 24"
          className="w-7 h-7 flex-shrink-0 text-[#3B82F6]"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
        >
          <circle cx="12" cy="12" r="10" strokeOpacity="0.2" />
          <circle cx="12" cy="12" r="6" strokeOpacity="0.35" />
          <circle cx="12" cy="12" r="2" fill="currentColor" stroke="none" />
          <line x1="12" y1="2" x2="12" y2="22" strokeOpacity="0.5" />
          <line x1="2" y1="12" x2="22" y2="12" strokeOpacity="0.5" />
          <line x1="4.9" y1="4.9" x2="19.1" y2="19.1" strokeOpacity="0.5" />
          <line x1="19.1" y1="4.9" x2="4.9" y2="19.1" strokeOpacity="0.5" />
        </svg>
        {expanded && (
          <div>
            <div className="text-sm font-bold text-[#E4E4E7] tracking-tight leading-none">
              SpAIder
            </div>
            <div className="text-[10px] text-[#A1A1AA] mt-0.5">Studio</div>
          </div>
        )}
      </div>

      {/* Navigation */}
      <nav aria-label="Menu" className="flex-1 min-h-0 overflow-y-auto px-2 py-3 flex flex-col gap-1">
        {PLACES.map((place) => (
          <Item key={place.label} place={place} expanded={expanded} count={place.label === "Reviews" ? waiting : 0} />
        ))}
        <button
          onClick={() => setMore(!showMore)}
          aria-expanded={showMore}
          aria-label="Advanced"
          title={!expanded ? "Advanced" : undefined}
          className={cn(
            "mt-2 flex items-center rounded-lg border border-transparent text-sm font-medium text-[#A1A1AA] transition-all hover:bg-white/5 hover:text-[#E4E4E7]",
            expanded ? "gap-3 px-3 py-2.5" : "justify-center p-2.5"
          )}
        >
          <SlidersHorizontal className={cn("flex-shrink-0", expanded ? "w-4 h-4" : "w-5 h-5")} />
          {expanded && (
            <>
              <span>Advanced</span>
              <ChevronDown className={cn("ml-auto h-3.5 w-3.5 transition-transform", showMore && "rotate-180")} />
            </>
          )}
        </button>
        {showMore &&
          ADVANCED.filter((place) => !place.needs || overview).map((place) => (
            <Item key={place.label} place={place} expanded={expanded} />
          ))}
      </nav>

      <Account expanded={expanded} />

      {/* Connection status */}
      <div
        className={cn(
          "px-3 py-3 border-t border-white/10 flex items-center gap-2",
          !expanded && "justify-center"
        )}
        title={
          connected === null
            ? "Checking connection..."
            : connected
            ? "API Connected"
            : "API Offline"
        }
      >
        <div className="relative flex-shrink-0">
          <div
            className={cn(
              "w-2 h-2 rounded-full",
              connected === null
                ? "bg-[#6B7280]"
                : connected
                ? "bg-[#10B981]"
                : "bg-[#EF4444]"
            )}
          />
          {connected === true && (
            <div className="absolute inset-0 w-2 h-2 rounded-full bg-[#10B981] animate-ping opacity-60" />
          )}
        </div>
        {expanded && (
          <>
            <span className="text-xs text-[#A1A1AA] flex-1">
              {connected === null
                ? "Checking..."
                : connected
                ? "API Connected"
                : "API Offline"}
            </span>
            {connected ? (
              <Wifi className="w-3.5 h-3.5 text-[#10B981]" />
            ) : (
              <WifiOff className="w-3.5 h-3.5 text-[#EF4444]" />
            )}
          </>
        )}
      </div>

      {/* Collapse toggle */}
      <button
        onClick={() => setChosen(!expanded)}
        aria-label={expanded ? "Collapse sidebar" : "Expand sidebar"}
        aria-expanded={expanded}
        className="absolute -right-3 top-1/2 -translate-y-1/2 w-6 h-6 rounded-full bg-black/60 border border-white/15 flex items-center justify-center text-[#A1A1AA] hover:text-[#E4E4E7] hover:border-[#3A3A45] transition-all z-10 shadow-md"
      >
        {expanded ? (
          <ChevronLeft className="w-3 h-3" />
        ) : (
          <ChevronRight className="w-3 h-3" />
        )}
      </button>
    </aside>
  );
}
