"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronDown, ChevronLeft, ChevronRight, LogOut, SlidersHorizontal, Wifi, WifiOff } from "lucide-react";
import { useMayAudit, useMe, useOrgMay } from "@/hooks/useAccess";
import ConfirmDialog from "@/components/shared/ConfirmDialog";
import Logo from "@/components/shared/Logo";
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
    <div className={cn("border-t border-side-ink/15 px-3 py-2 flex items-center gap-2", !expanded && "justify-center px-0")}>
      {expanded && (
        <span className="min-w-0 flex-1 truncate text-xs text-side-quiet" title={name}>
          {name}
        </span>
      )}
      <button
        onClick={() => void leave()}
        disabled={busy}
        aria-label={`Sign out ${name}`}
        title="Sign out"
        className="rounded p-1.5 text-side-quiet hover:bg-side-sel/60 hover:text-side-ink disabled:opacity-50"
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

/** Where an item leads. The audit log is for stewards and auditors. Everyone else starts with a page that is not a refusal. */
function useStart(place: Place): string {
  const mayAudit = useMayAudit();
  return (place.pages.find((page) => page.href !== "/audit" || mayAudit) ?? place.pages[0]).href;
}

/** How many reviews wait. The marker is only ever for that. */
function Waiting({ count, className }: { count: number; className?: string }) {
  if (count === 0) return null;
  return (
    <span className={cn("rounded bg-mark font-bold leading-none tabular-nums text-mark-ink", className)}>
      <span aria-hidden="true">{count > 99 ? "99+" : count}</span>
      <span className="sr-only">, {count} waiting for you</span>
    </span>
  );
}

function Item({ place, expanded, count = 0 }: { place: Place; expanded: boolean; count?: number }) {
  const active = isIn(place, usePathname());
  const { label, icon: Icon } = place;
  return (
    <Link
      href={useStart(place)}
      title={!expanded ? label : undefined}
      aria-current={active ? "page" : undefined}
      className={cn(
        "relative flex items-center rounded-lg text-sm transition-colors",
        expanded ? "gap-3 px-3 py-2.5" : "justify-center p-2.5",
        active ? "bg-side-sel font-bold text-side-ink" : "font-medium text-side-quiet hover:bg-side-sel/60 hover:text-side-ink"
      )}
    >
      <Icon className={cn("flex-shrink-0", expanded ? "w-4 h-4" : "w-5 h-5")} />
      {expanded ? <span>{label}</span> : <span className="sr-only">{label}</span>}
      <Waiting
        count={count}
        className={expanded ? "ml-auto px-1.5 py-1 text-[11px]" : "absolute right-0.5 top-0.5 px-1 py-0.5 text-[10px]"}
      />
    </Link>
  );
}

/** Whether the server answers. `null` until the first answer. */
function Connection({ connected, expanded }: { connected: boolean | null; expanded: boolean }) {
  return (
    <div
      className={cn(
        "px-3 py-3 border-t border-side-ink/15 flex items-center gap-2",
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
              ? "bg-quiet"
              : connected
              ? "bg-yes"
              : "bg-no"
          )}
        />
        {connected === true && (
          <div className="absolute inset-0 w-2 h-2 rounded-full bg-yes animate-ping opacity-60" />
        )}
      </div>
      {expanded && (
        <>
          <span className="text-xs text-side-quiet flex-1">
            {connected === null
              ? "Checking..."
              : connected
              ? "API Connected"
              : "API Offline"}
          </span>
          {connected ? (
            <Wifi className="w-3.5 h-3.5 text-yes" />
          ) : (
            <WifiOff className="w-3.5 h-3.5 text-no" />
          )}
        </>
      )}
    </div>
  );
}

const TAB = "flex min-h-12 items-center justify-center gap-1.5 rounded-md text-sm";
const tabLook = (active: boolean) => (active ? "bg-side-sel font-bold text-side-ink" : "text-side-quiet");

function Tab({ place, count = 0 }: { place: Place; count?: number }) {
  const active = isIn(place, usePathname());
  return (
    <Link href={useStart(place)} aria-current={active ? "page" : undefined} className={cn(TAB, tabLook(active))}>
      {place.label}
      <Waiting count={count} className="px-1.5 py-1 text-[11px]" />
    </Link>
  );
}

const ON_THE_BAR = ["Reviews", "Memory", "Activity"];

/** On a phone the menu is a bar at the bottom, and everything else is behind "More". */
function Bar({ places, waiting, connected }: { places: Place[]; waiting: number; connected: boolean | null }) {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const more = useRef<HTMLButtonElement>(null);
  const rest = places.filter((place) => !ON_THE_BAR.includes(place.label));

  useEffect(() => {
    if (!open) return;
    const close = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      more.current?.focus();
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [open]);

  return (
    <div className="relative z-40 flex-shrink-0 bg-side pb-[env(safe-area-inset-bottom)]">
      <nav aria-label="Menu" className="relative z-10 grid grid-cols-4 gap-1 bg-side p-2">
        {places
          .filter((place) => ON_THE_BAR.includes(place.label))
          .map((place) => (
            <Tab key={place.label} place={place} count={place.label === "Reviews" ? waiting : 0} />
          ))}
        <button
          ref={more}
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          aria-controls={open ? "more" : undefined}
          className={cn(TAB, tabLook(open || rest.some((place) => isIn(place, pathname))))}
        >
          More
          {connected === false && (
            <span className="h-2 w-2 rounded-full bg-no">
              <span className="sr-only">, API Offline</span>
            </span>
          )}
        </button>
      </nav>
      {open && (
        <>
          <div aria-hidden onClick={() => setOpen(false)} className="fixed inset-0 bg-veil/60" />
          <div id="more" className="absolute inset-x-0 bottom-full max-h-[70dvh] overflow-y-auto rounded-t-xl bg-side p-3">
            <nav aria-label="More" onClick={() => setOpen(false)} className="flex flex-col gap-1 pb-3">
              {rest.map((place) => (
                <Item key={place.label} place={place} expanded />
              ))}
            </nav>
            <Account expanded />
            <Connection connected={connected} expanded />
          </div>
        </>
      )}
    </div>
  );
}

export default function Sidebar() {
  const narrow = useNarrow();
  const [expanded, setExpanded] = useState(true);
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

  const advanced = ADVANCED.filter((place) => !place.needs || overview);
  if (narrow) return <Bar places={[...PLACES, ...advanced]} waiting={waiting} connected={connected} />;

  return (
    <aside
      className={cn(
        "flex flex-col bg-side h-full transition-all duration-300 relative flex-shrink-0",
        expanded ? "w-56" : "w-16"
      )}
    >
      {/* Logo */}
      <div
        className={cn(
          "flex items-center gap-2.5 px-4 pt-5 pb-3",
          !expanded && "justify-center px-0"
        )}
      >
        <Logo className="w-8 h-8 flex-shrink-0 text-side-ink" />
        {expanded && <span className="text-lg font-extrabold leading-none text-side-ink">SpAIder</span>}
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
            "mt-2 flex items-center rounded-lg text-sm font-medium text-side-quiet transition-all hover:bg-side-sel/60 hover:text-side-ink",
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
          advanced.map((place) => (
            <Item key={place.label} place={place} expanded={expanded} />
          ))}
      </nav>

      <Account expanded={expanded} />

      <Connection connected={connected} expanded={expanded} />

      {/* Collapse toggle */}
      <button
        onClick={() => setExpanded(!expanded)}
        aria-label={expanded ? "Collapse sidebar" : "Expand sidebar"}
        aria-expanded={expanded}
        className="absolute -right-3 top-1/2 -translate-y-1/2 w-6 h-6 rounded-full bg-card border border-edge flex items-center justify-center text-quiet hover:text-ink transition-all z-10 shadow-md"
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
