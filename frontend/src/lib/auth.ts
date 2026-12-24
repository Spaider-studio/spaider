/**
 * Being signed in is a cookie that the API sets and scripts cannot read, so a new tab is signed in as well.
 * The API key itself is sent once, when signing in, and kept nowhere in the browser.
 */
const API = "/api/v1";
// The API accepts the cookie only together with this header, which no other website can send.
const STUDIO = { "X-Spaider-Studio": "1" };

/** Why someone could not be signed in: refused with a reason, or the server is not there. */
export class SignInError extends Error {
  constructor(readonly why: "refused" | "unreachable", message: string) {
    super(message);
    this.name = "SignInError";
  }
}

async function detailOf(response: Response): Promise<string | undefined> {
  const body = (await response.json().catch(() => null)) as { detail?: unknown; error?: unknown } | null;
  const said = body?.detail ?? body?.error;
  return typeof said === "string" ? said : undefined;
}

/** Signs this browser in with an API key, or with the code from `spaider studio`. */
export async function signIn(proof: { api_key: string } | { code: string }): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${API}/auth/session`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...STUDIO },
      body: JSON.stringify(proof),
    });
  } catch {
    throw new SignInError("unreachable", "The server cannot be reached.");
  }
  if (response.ok) {
    elsewhere = null;
    return;
  }
  const detail = await detailOf(response);
  // Without an answer from the API, whatever stands in front of it says 5xx.
  if (response.status >= 500 || !detail) throw new SignInError("unreachable", "The server does not answer.");
  throw new SignInError("refused", detail);
}

let leaving = false;
/** What the tabs of this browser tell each other about signing out. The one that says it does not hear it. */
type SigningOut = "begins" | "done" | "failed";
// How far another tab is, or this one after it failed. Whoever signs in here next did not ask for the page that is
// open now.
let elsewhere: SigningOut | null = null;
const tabs =
  typeof window === "undefined" || typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("spaider-sign-out");
tabs?.addEventListener("message", ({ data }: MessageEvent<SigningOut>) => {
  elsewhere = data;
  if (data === "done") toSignIn();
});

// A server that is gone may not even refuse the connection.
const SIGN_OUT_TIMEOUT_MS = 10_000;

/**
 * Ends the session on the server and in this browser, in every tab. Only the server can do that: scripts cannot remove
 * the cookie. If it does not say that it did, the answer is false and the page stays, because the session may be valid.
 *
 * From the first line on, nothing else leads away from the page. A request in the background may be told that the
 * session is over before this one is answered, and would send the next person to the page of the one who left.
 */
export async function signOut(): Promise<boolean> {
  leaving = true;
  tabs?.postMessage("begins" satisfies SigningOut);
  const ended = await fetch(`${API}/auth/session`, {
    method: "DELETE",
    headers: STUDIO,
    signal: AbortSignal.timeout(SIGN_OUT_TIMEOUT_MS),
  }).then(
    (response) => response.ok || response.status === 401,
    () => false,
  );
  tabs?.postMessage((ended ? "done" : "failed") satisfies SigningOut);
  if (!ended) {
    leaving = false;
    // Perhaps only the answer was lost. Then the next request is refused, and leads to the plain sign-in page.
    elsewhere = "begins";
    return false;
  }
  askAgainWhenBroughtBack();
  leaveFor("/login");
  return true;
}

/** The back button can bring the page back as it was. Then it has to ask who is signed in. */
function askAgainWhenBroughtBack(): void {
  window.addEventListener("pageshow", (event) => event.persisted && window.location.reload(), { once: true });
}

/** A real navigation, not the router's: nothing of the person who was signed in stays in memory. */
function leaveFor(page: string): void {
  window.location.assign(page);
}

/** Where to go after signing in: the page that was asked for, never another website. */
export function nextPage(search: string): string {
  const next = new URLSearchParams(search).get("next") ?? "/";
  return /^\/(?![/\\])/.test(next) ? next : "/";
}

let staying = false;

/**
 * While something is on the page that is shown only once, a session that is over does not lead away from it. The
 * requests that find out are often not the person's own: the menu asks for the number of reviews all the time.
 */
export function stayOnPage(stay: boolean): void {
  staying = stay;
  if (elsewhere === "done") toSignIn();
}

function toSignIn(): void {
  if (leaving || staying) return;
  const { pathname, search } = window.location;
  if (pathname.startsWith("/login")) return;
  if (elsewhere === "begins" || elsewhere === "done") {
    askAgainWhenBroughtBack();
    leaveFor("/login");
    return;
  }
  const from = pathname === "/" ? "" : `?${new URLSearchParams({ next: pathname + search })}`;
  leaveFor(`/login${from}`);
}

/** fetch as the signed-in person. A 401 means that the session is over: go to the sign-in page. */
export async function authFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers({ ...STUDIO });
  new Headers(init.headers).forEach((value, name) => headers.set(name, value));
  if (typeof window !== "undefined" && new URL(input, window.location.origin).origin !== window.location.origin) {
    // The cookie belongs to this address. A ticket stands for it, once, at the API's own.
    headers.set("X-Spaider-Ticket", await connectionTicket());
  }
  const response = await fetch(input, { ...init, headers });
  if (response.status === 401 && typeof window !== "undefined") toSignIn();
  return response;
}

/** A single-use ticket for a WebSocket or EventSource URL, which cannot carry headers. */
export async function connectionTicket(baseUrl = API): Promise<string> {
  const response = await authFetch(`${baseUrl}/auth/ticket`, { method: "POST" });
  if (!response.ok) throw new Error(`Ticket request failed: ${response.status}`);
  return ((await response.json()) as { ticket: string }).ticket;
}
