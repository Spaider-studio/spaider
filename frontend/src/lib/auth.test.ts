import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// A page that is being left stays that way, so each test gets a page of its own.
let auth: typeof import("./auth");
beforeEach(async () => {
  vi.resetModules();
  auth = await import("./auth");
});
afterEach(() => vi.unstubAllGlobals());

function stubFetch(...answers: (Response | Error)[]) {
  const mock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () => {
    const answer = answers.length > 1 ? answers.shift()! : answers[0];
    if (answer instanceof Error) throw answer;
    return answer;
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}
const json = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status });
const headersOf = (mock: ReturnType<typeof stubFetch>, call = 0) => new Headers(mock.mock.calls[call][1]?.headers);

function at(pathname: string, search = "") {
  const assign = vi.fn();
  vi.stubGlobal("location", { origin: "http://studio", pathname, search, assign });
  return assign;
}

describe("signing in", () => {
  it("sends the key once and keeps it nowhere", async () => {
    const mock = stubFetch(json(201));
    await auth.signIn({ api_key: "sk-1" });

    expect(mock.mock.calls[0][0]).toBe("/api/v1/auth/session");
    expect(mock.mock.calls[0][1]?.body).toBe('{"api_key":"sk-1"}');
    expect(JSON.stringify([{ ...sessionStorage }, { ...localStorage }, document.cookie])).not.toContain("sk-1");
  });

  it("tells a refused key from a server that is not there", async () => {
    stubFetch(json(403, { detail: "This account is disabled." }));
    await expect(auth.signIn({ api_key: "x" })).rejects.toMatchObject({ why: "refused", message: "This account is disabled." });

    for (const gone of [new TypeError("Failed to fetch"), new Response("Internal Server Error", { status: 500 }), json(502, { detail: "x" })]) {
      stubFetch(gone);
      await expect(auth.signIn({ api_key: "x" })).rejects.toMatchObject({ why: "unreachable" });
    }
  });

  it("leaves nothing behind when signing out, also if the server is gone", async () => {
    const assign = at("/studio");
    const mock = stubFetch(new TypeError("Failed to fetch"));
    await auth.signOut();
    expect(mock.mock.calls[0][1]?.method).toBe("DELETE");
    expect(assign).toHaveBeenCalledWith("/login");
  });

  for (const [ends, answer] of [["is answered", () => json(200)], ["fails", () => new TypeError("Failed to fetch")]] as const) {
    it(`alone decides where to go, whatever a request in the background is told, if it ${ends}`, async () => {
      const assign = at("/reviews");
      let end = () => {};
      vi.stubGlobal("fetch", (_: string, init?: RequestInit) => {
        if (init?.method !== "DELETE") return Promise.resolve(json(401));
        return new Promise((resolve, reject) => {
          end = () => {
            const said = answer();
            if (said instanceof Error) reject(said);
            else resolve(said);
          };
        });
      });

      const leaving = auth.signOut();
      // The session is over on the server, but this browser does not know yet.
      await auth.authFetch("/api/v1/reviews/count");
      expect(assign).not.toHaveBeenCalled();
      end();
      await leaving;
      // The page is still there until the next one has loaded.
      await auth.authFetch("/api/v1/reviews/count");
      expect(assign.mock.calls).toEqual([["/login"]]);
    });
  }

  it("leaves although a key is shown, and putting that away changes nothing", async () => {
    const assign = at("/settings");
    stubFetch(json(401));
    auth.stayOnPage(true);
    const leaving = auth.signOut();
    auth.stayOnPage(false);
    await auth.authFetch("/api/v1/reviews/count");
    await leaving;
    expect(assign.mock.calls).toEqual([["/login"]]);
  });

  it("asks who is signed in if the browser brings the page back", async () => {
    at("/reviews");
    const reload = vi.fn();
    Object.assign(window.location, { reload });
    stubFetch(json(200));
    await auth.signOut();
    window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    expect(reload).toHaveBeenCalled();
  });
});

describe("calls", () => {
  it("say that a page of the Studio asks, which other websites cannot", async () => {
    const mock = stubFetch(json(200));
    await auth.authFetch("/api/v1/x", { headers: { "Content-Type": "application/json" } });
    expect(headersOf(mock).get("X-Spaider-Studio")).toBe("1");
    expect(headersOf(mock).get("Content-Type")).toBe("application/json");
  });

  it("carry a ticket to the API's own address, where the cookie does not go", async () => {
    at("/studio");
    const mock = stubFetch(json(201, { ticket: "tk-1" }), json(200));
    await auth.authFetch("http://studio:8000/api/v1/ingest/file", { method: "POST" });
    expect(mock.mock.calls.map(([url]) => url)).toEqual(["/api/v1/auth/ticket", "http://studio:8000/api/v1/ingest/file"]);
    expect(headersOf(mock, 1).get("X-Spaider-Ticket")).toBe("tk-1");
    expect(headersOf(mock, 0).has("X-Spaider-Ticket")).toBe(false);
  });

  it("lead to the sign-in page when the session is over, and back afterwards", async () => {
    const assign = at("/reviews", "?a=1");
    stubFetch(json(401));
    await auth.authFetch("/api/v1/x");
    expect(assign).toHaveBeenCalledWith("/login?next=%2Freviews%3Fa%3D1");
    expect(auth.nextPage("?next=%2Freviews%3Fa%3D1")).toBe("/reviews?a=1");
  });

  it("do not lead away from what is shown only once", async () => {
    const assign = at("/settings");
    stubFetch(json(401));
    auth.stayOnPage(true);
    await auth.authFetch("/api/v1/reviews/count");
    expect(assign).not.toHaveBeenCalled();
    auth.stayOnPage(false);
    await auth.authFetch("/api/v1/reviews/count");
    expect(assign).toHaveBeenCalledWith("/login?next=%2Fsettings");
  });

  it("never lead to another website", () => {
    for (const evil of ["https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)"]) {
      expect(auth.nextPage(`?next=${encodeURIComponent(evil)}`)).toBe("/");
    }
  });

  it("get a ticket without the session in its address", async () => {
    const mock = stubFetch(json(201, { ticket: "tk-abc" }));
    await expect(auth.connectionTicket()).resolves.toBe("tk-abc");
    expect(mock.mock.calls[0][0]).toBe("/api/v1/auth/ticket");
  });
});
