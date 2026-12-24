import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { SpaiderClient } from "../src/index";

// What the server really offers. Written by scripts/gen_api_docs.py and checked in CI.
const spec = JSON.parse(readFileSync(new URL("../../python/contract/openapi.json", import.meta.url), "utf-8"));

// Every method, with arguments that use all of its parameters.
const CALLS: Record<string, unknown[]> = {
  remember: ["text", { kind: "note", session_id: "s", source: "s", occurred_at: "2026-01-01T00:00:00Z", clearance_level: 1 }],
  rememberMany: [[{ content: "a", location: { x: 1, y: 2 }, metadata: {}, idempotency_key: "k" }]],
  recall: ["q", { limit: 3, federated: true, kinds: ["note"], session_id: "s", since: "2026-01-01T00:00:00Z", until: "2026-01-02T00:00:00Z", near: { x: 1, y: 2 }, radius: 2, as_of: "2026-01-02T00:00:00Z" }],
  query: ["q", 3],
  ingest: ["text", "source"],
  feedback: ["q1", true, ["n1"]],
  sleep: [],
  sleepReport: [],
  requestGrant: ["kb2", { node_types: ["A"], relation_types: ["R"], max_clearance: 1, expires_at: "2030-01-01T00:00:00Z" }, "kb1"],
  listGrants: [],
  approveGrant: ["g1", { node_types: ["A"], relation_types: ["R"], max_clearance: 1, expires_at: "2030-01-01T00:00:00Z" }],
  denyGrant: ["g1"],
  revokeGrant: ["g1"],
  createKpr: ["kb2", ["n1"], "title", "kb1"],
  getKpr: ["k1"],
  listKprs: ["kb1"],
  approveKpr: ["k1"],
  rejectKpr: ["k1"],
  revertKpr: ["k1"],
};

type Schema = { $ref?: string; anyOf?: Schema[]; type?: string; properties?: Record<string, Schema>; required?: string[]; items?: Schema };

function resolve(schema: Schema): Schema {
  if (schema.$ref) return resolve(spec.components.schemas[schema.$ref.split("/").at(-1)!]);
  const option = schema.anyOf?.find((one) => one.type !== "null");
  return option ? resolve(option) : schema;
}

function check(value: unknown, raw: Schema): void {
  const schema = resolve(raw);
  if (Array.isArray(value)) return value.forEach((item) => check(item, schema.items ?? {}));
  if (typeof value !== "object" || value === null || !schema.properties) return;
  expect(Object.keys(schema.properties)).toEqual(expect.arrayContaining(Object.keys(value)));
  expect(Object.keys(value)).toEqual(expect.arrayContaining(schema.required ?? []));
  for (const [name, item] of Object.entries(value)) check(item, schema.properties[name]);
}

describe("the client and the API", () => {
  it("checks every method", () => {
    const methods = Object.getOwnPropertyNames(SpaiderClient.prototype).filter((name) => !["constructor", "kb", "request"].includes(name));
    expect(Object.keys(CALLS).sort()).toEqual(methods.sort());
  });

  it.each(Object.keys(CALLS))("agree on %s", async (name) => {
    let checked = false;
    const fetch = async (input: string, init: RequestInit) => {
      const url = new URL(input);
      const template = Object.keys(spec.paths)
        .sort((a, b) => a.split("{").length - b.split("{").length)
        .find((path) => new RegExp(`^${path.replace(/\{[^}]+\}/g, "[^/]+")}$`).test(url.pathname) && spec.paths[path][init.method!.toLowerCase()]);
      expect(template, `${init.method} ${url.pathname}`).toBeDefined();
      const operation = spec.paths[template!][init.method!.toLowerCase()];
      const known = (operation.parameters ?? []).filter((one: { in: string }) => one.in === "query").map((one: { name: string }) => one.name);
      expect(known).toEqual(expect.arrayContaining([...url.searchParams.keys()]));
      if (init.body) check(JSON.parse(init.body as string), operation.requestBody.content["application/json"].schema);
      checked = true;
      return new Response("{}");
    };
    const client = new SpaiderClient({ baseUrl: "http://h", apiKey: "k", agentId: "kb1", fetch: fetch as unknown as typeof globalThis.fetch });

    await (client as unknown as Record<string, (...args: unknown[]) => Promise<unknown>>)[name](...CALLS[name]);

    expect(checked).toBe(true);
  });
});
