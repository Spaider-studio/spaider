import { readFileSync } from "node:fs";
import { resolve as path } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";

/**
 * Every call of the Studio against the API's own description, which CI keeps current.
 * A route, parameter or field that the server does not have fails here, not in front of a person.
 */
const spec = JSON.parse(readFileSync(path(__dirname, "../../../sdk/python/contract/openapi.json"), "utf-8"));

const file = new File(["x"], "x.txt");
const CALLS: { [name: string]: unknown[] } = {
  ingestText: ["text", "kb", "source"],
  ingestFile: [file, "kb"],
  ingestFiles: [[file], "kb"],
  ingestUrl: [["https://example.com"], "kb"],
  getConnectorStatus: ["c1"],
  getGraph: ["kb", 10, 5],
  getGraphStats: ["kb"],
  getMultiverseGraph: [10],
  getGraphClusters: ["kb", 1],
  queryNL: ["question", "kb", 5],
  queryCypher: ["MATCH (n) RETURN n", "kb"],
  deleteNode: ["n1", "kb"],
  getAgents: [],
  createAgent: [{ name: "a", clearance_level: 1 }],
  updateAgent: ["kb", { name: "b" }],
  deleteAgentInteractions: ["kb"],
  importAgentGraph: [file, "kb", true],
  deleteAgent: ["kb"],
  rotateAgentKey: ["kb"],
  listGrants: [],
  requestGrant: [{ source_kb: "a", target_kb: "b", max_clearance: 1, expires_at: "2099-01-01T00:00:00Z" }],
  approveGrant: ["g1", { expires_at: "2099-01-01T00:00:00Z" }],
  denyGrant: ["g1"],
  revokeGrant: ["g1"],
  listKprs: ["kb"],
  getKpr: ["k1"],
  createKpr: [{ source_kb: "a", target_kb: "b", node_ids: ["n"], title: "t" }],
  decideKpr: ["k1", "approve"],
  listSwarmLinks: [],
  deleteSwarmLink: [{ grant_id: "g1" }],
  whoAmI: [],
  listPrincipals: [],
  setClearance: ["p1", 2],
  disablePrincipal: ["p1"],
  enablePrincipal: ["p1"],
  listGroups: [],
  createGroup: ["team"],
  deleteGroup: ["g1"],
  addToGroup: ["g1", "p1"],
  removeFromGroup: ["g1", "p1"],
  rotateOwnKey: [],
  getUsage: ["kb", 30],
  recall: ["kb", "words", 5],
  createUser: [{ name: "a", email: "a@example.com", clearance_level: 1 }],
  createServiceAccount: ["kb", { name: "a", role: "reader", clearance_level: 1 }],
  listMembers: ["kb"],
  setMemberRole: ["kb", "p1", "reader"],
  removeMember: ["kb", "p1"],
  getSleepReport: ["kb"],
  runSleep: ["kb"],
  listFineTuneProviders: [],
  listModelVersions: ["kb"],
  refreshModelVersion: ["v1"],
  createModelVersion: [{ agent_id: "kb", provider: "openai", base_model: "m", data_clearance: 1 }],
  evaluateModelVersion: ["v1", [{ question: "q", expected: "a" }]],
  cancelModelVersion: ["v1"],
  promoteModelVersion: ["v1"],
  rollbackModel: ["kb"],
  synthesize: [{ agent_id: "kb", strategy: "all", max_samples: 1, output_format: "openai", min_confidence: 0.5, min_path_length: 2 }],
  downloadDataset: ["d1"],
  generateAgenticDataset: [{ agentId: "kb", numSamples: 5, concurrency: 1 }],
  exportChatML: ["kb"],
  exportDpo: ["kb"],
  swarmIntelligenceQuery: ["question", ["kb"]],
  getWorkflowRuns: ["kb", "2026-01-01T00:00:00+00:00|w1"],
  getReplayEvents: ["w1"],
  getSwarmHealth: [],
  getSystemSettings: [],
  setReflectionEnabled: [true],
  getMemoryMode: ["kb"],
  setMemoryMode: ["kb", "on"],
  getSupersession: ["kb"],
  setSupersession: ["kb", true],
  getConsolidationConfig: ["kb"],
  setConsolidationConfig: ["kb", 24],
  consolidateNow: ["kb"],
  listReviews: ["kb", "open", "2026-01-01T00:00:00+00:00"],
  getReview: ["r1"],
  countReviews: [],
  acceptReview: ["r1", ["f1"]],
  listOldFacts: ["kb"],
  setAskAfter: ["kb", 90],
  answerStillTrue: ["kb", "f1", true],
  rejectReview: ["r1", "reason"],
  keepBothReview: ["r1"],
  undoReview: ["r1"],
  getReviewMode: ["kb"],
  setReviewMode: ["kb", "all"],
};
// Asks the Studio's own server, not the API.
const ELSEWHERE = ["getServiceHealth"];

type Schema = { $ref?: string; anyOf?: Schema[]; type?: string; properties?: Record<string, Schema>; required?: string[]; items?: Schema };

function resolve(schema: Schema): Schema {
  if (schema.$ref) return resolve(spec.components.schemas[schema.$ref.split("/").at(-1)!]);
  const option = schema.anyOf?.find((one) => one.type !== "null");
  return option ? resolve(option) : schema;
}

function check(value: unknown, raw: Schema): void {
  const schema = resolve(raw);
  if (Array.isArray(value)) return value.forEach((item) => check(item, schema.items ?? {}));
  if (typeof value !== "object" || value === null || value instanceof File || !schema.properties) return;
  expect(Object.keys(schema.properties)).toEqual(expect.arrayContaining(Object.keys(value)));
  expect(Object.keys(value)).toEqual(expect.arrayContaining(schema.required ?? []));
  for (const [name, item] of Object.entries(value)) check(item, schema.properties[name]);
}

afterEach(() => vi.unstubAllGlobals());

describe("the Studio and the API", () => {
  it("checks every call", () => {
    const calls = Object.entries(api).filter(([name, value]) => typeof value === "function" && name !== "ApiError").map(([name]) => name);
    expect([...Object.keys(CALLS), ...ELSEWHERE].sort()).toEqual(calls.sort());
  });

  it.each(Object.keys(CALLS))("agree on %s", async (name) => {
    let checked = 0;
    vi.stubGlobal("fetch", async (input: string, init: RequestInit = {}) => {
      const url = new URL(input, "http://studio");
      const method = (init.method ?? "GET").toLowerCase();
      const template = Object.keys(spec.paths)
        .sort((a, b) => a.split("{").length - b.split("{").length)
        .find((one) => new RegExp(`^${one.replace(/\{[^}]+\}/g, "[^/]+")}$`).test(url.pathname) && spec.paths[one][method]);
      expect(template, `${method} ${url.pathname}`).toBeDefined();
      const operation = spec.paths[template!][method];
      const parameters: { in: string; name: string; required?: boolean }[] = (operation.parameters ?? []).filter((one: { in: string }) => one.in === "query");
      expect(parameters.map((one) => one.name)).toEqual(expect.arrayContaining([...url.searchParams.keys()]));
      expect([...url.searchParams.keys()]).toEqual(expect.arrayContaining(parameters.filter((one) => one.required).map((one) => one.name)));
      const [[type, body]] = Object.entries<{ schema: Schema }>(operation.requestBody?.content ?? { none: { schema: {} } });
      if (init.body instanceof FormData) {
        expect(type).toBe("multipart/form-data");
        check(Object.fromEntries(init.body.entries()), body.schema);
      } else if (init.body) {
        check(JSON.parse(init.body as string), body.schema);
      } else {
        expect(operation.requestBody?.required ?? false).toBe(false);
      }
      checked += 1;
      return new Response(JSON.stringify({ workflows: [], events: [], agents: [], members: [], principals: [], reviews: [] }));
    });

    // Only the question is checked here. An empty answer may be too little for the function to go on.
    await (api as unknown as Record<string, (...args: unknown[]) => Promise<unknown>>)[name](...CALLS[name]).catch((error: Error) => {
      if (error.name === "AssertionError") throw error;
    });

    expect(checked).toBeGreaterThan(0);
  });
});
