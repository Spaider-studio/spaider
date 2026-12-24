import { authFetch } from "./auth";
import { backendUrl } from "./constants";
import type {
  ClusterGraphPayload,
  GraphPayload,
  GraphStats,
  Agent,
  AgentImportResponse,
  ClearanceLevel,
  IngestResponse,
  QueryResponse,
  SynthesizeResult,
  CypherResponse,
  WorkflowRun,
  ReplayEvent,
} from "./types";

// Relative URL — Next.js rewrite proxies /api/* → backend
const BASE_URL = "/api/v1";

/** An answer that is not a success. ``status`` tells "not there" from "went wrong". */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiError";
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const url = `${BASE_URL}${path}`;
  const res = await authFetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...options.headers,
    },
    ...options,
  });

  if (!res.ok) {
    let message = `HTTP ${res.status}: ${res.statusText}`;
    try {
      const err = await res.json();
      message = err.detail ?? err.message ?? message;
    } catch {
      // ignore parse errors
    }
    throw new ApiError(message, res.status);
  }

  return res.json() as Promise<T>;
}

// ---- Ingest ----------------------------------------------------------------

export async function ingestText(
  text: string,
  agentId: string,
  source?: string
): Promise<IngestResponse> {
  return request<IngestResponse>("/ingest", {
    method: "POST",
    body: JSON.stringify({ text, agent_id: agentId, source }),
  });
}


export async function ingestFile(
  file: File,
  agentId: string
): Promise<IngestResponse> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("agent_id", agentId);

  const res = await authFetch(`${BASE_URL}/ingest/file`, {
    method: "POST",
    body: formData,
  });

  if (!res.ok) {
    let message = `HTTP ${res.status}: ${res.statusText}`;
    try {
      const err = await res.json();
      message = err.detail ?? err.message ?? message;
    } catch {
      // ignore
    }
    throw new Error(message);
  }

  return res.json() as Promise<IngestResponse>;
}

/** Upload multiple files (PDF, DOCX, PPTX, HTML, MD, TXT) in one request. */
export async function ingestFiles(
  files: File[],
  agentId: string
): Promise<IngestResponse> {
  const formData = new FormData();
  files.forEach((f) => formData.append("files", f));
  formData.append("agent_id", agentId);

  const res = await authFetch(`${BASE_URL}/ingest/files`, {
    method: "POST",
    body: formData,
  });

  if (!res.ok) {
    let message = `HTTP ${res.status}: ${res.statusText}`;
    try {
      const err = await res.json();
      message = err.detail ?? err.message ?? message;
    } catch {
      // ignore
    }
    throw new Error(message);
  }

  return res.json() as Promise<IngestResponse>;
}

/** Fetch one or more URLs and ingest their content (supports incremental sync). */
export async function ingestUrl(
  urls: string[],
  agentId: string
): Promise<IngestResponse> {
  return request<IngestResponse>("/ingest/url", {
    method: "POST",
    body: JSON.stringify({ urls, agent_id: agentId }),
  });
}

// ---- Connectors (observability) --------------------------------------------

export interface ConnectorStatus {
  connector_id: string;
  /** "idle" before first run; "done" or "error" after. */
  status: "idle" | "done" | "error";
  last_run_at: string | null;
  records_processed: number;
  last_error: string | null;
}

/** Poll GET /connectors/{id}/status for last-run stats. */
export async function getConnectorStatus(
  connectorId: string
): Promise<ConnectorStatus> {
  return request<ConnectorStatus>(`/connectors/${connectorId}/status`);
}

// ---- Graph -----------------------------------------------------------------

export async function getGraph(
  agentId?: string,
  limit = 2000,
  offset = 0,
): Promise<GraphPayload> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (agentId) params.set("agent_id", encodeURIComponent(agentId));
  return request<GraphPayload>(`/graph?${params}`);
}

export async function getGraphStats(agentId?: string): Promise<GraphStats> {
  const params = agentId ? `?agent_id=${encodeURIComponent(agentId)}` : "";
  return request<GraphStats>(`/graph/stats${params}`);
}

export async function getMultiverseGraph(limit = 2000): Promise<GraphPayload> {
  return request<GraphPayload>(`/graph/multiverse?limit=${limit}`);
}

export async function getGraphClusters(
  agentId: string,
  zoomLevel = 0
): Promise<ClusterGraphPayload> {
  const params = new URLSearchParams({
    agent_id: agentId,
    zoom_level: String(zoomLevel),
  });
  return request<ClusterGraphPayload>(`/graph/clusters?${params}`);
}

// ---- Query -----------------------------------------------------------------

export async function queryNL(
  question: string,
  agentId: string,
  topK?: number
): Promise<QueryResponse> {
  return request<QueryResponse>("/query", {
    method: "POST",
    body: JSON.stringify({ question, agent_id: agentId, ...(topK != null && { top_k: topK }) }),
  });
}

export async function queryCypher(
  cypher: string,
  agentId: string
): Promise<CypherResponse> {
  return request<CypherResponse>("/query/cypher", {
    method: "POST",
    body: JSON.stringify({ cypher, agent_id: agentId }),
  });
}

// ---- Nodes -----------------------------------------------------------------

export async function deleteNode(
  nodeId: string,
  agentId: string | null
): Promise<{ success: boolean; deleted_node_id: string; deleted_edges: number }> {
  const owner = agentId ? `?${new URLSearchParams({ agent_id: agentId })}` : "";
  return request(`/node/${encodeURIComponent(nodeId)}${owner}`, { method: "DELETE" });
}

// ---- Agents ----------------------------------------------------------------

export async function getAgents(): Promise<Agent[]> {
  const res = await request<{ agents: Agent[]; total: number } | Agent[]>("/agents");
  return Array.isArray(res) ? res : res.agents;
}

/** Request shape for agent creation — mirrors backend AgentCreateRequest. */
export interface AgentCreateRequest {
  name: string;
  description?: string;
  permissions: string[];
  /**
   * Diplomat Protocol clearance level (1 = Public … 5 = Top Secret).
   * Defaults to 1 on the backend when omitted; always send explicitly
   * from the UI so the value reflects the user's intent.
   */
  clearance_level: ClearanceLevel;
  interaction_memory?: boolean;
}

/** Request shape for agent update — same fields as create; id comes from the URL. */
export type AgentUpdateRequest = AgentCreateRequest;

export async function createAgent(data: AgentCreateRequest): Promise<Agent> {
  const res = await request<{ success: boolean; agent: Agent } | Agent>("/agents", {
    method: "POST",
    body: JSON.stringify(data),
  });
  return "agent" in res ? res.agent : res;
}

export async function updateAgent(
  agentId: string,
  data: AgentUpdateRequest
): Promise<Agent> {
  const res = await request<{ success: boolean; agent: Agent } | Agent>(
    `/agents/${agentId}`,
    { method: "PUT", body: JSON.stringify(data) }
  );
  return "agent" in res ? res.agent : res;
}

export async function deleteAgentInteractions(
  agentId: string
): Promise<{ success: boolean; agent_id: string; deleted_count: number }> {
  return request(`/agents/${agentId}/interactions`, { method: "DELETE" });
}

/**
 * Stream-import a .ndjson file produced by exportAgentGraph().
 *
 * Uses a direct authFetch() to the backend (bypassing the Next.js proxy) because
 * large file uploads for 100k+ node graphs can exceed the proxy's body-size
 * and timeout limits.
 *
 * @param file           The .ndjson file selected by the user.
 * @param targetAgentId  If provided, ignore the agent_id in the file's metadata
 *                       and append the graph into this existing agent. Always
 *                       MERGE — never destroys existing data. Use this when
 *                       importing into an agent you already created.
 * @param merge          Only relevant when `targetAgentId` is omitted. If true,
 *                       merge into the file's metadata agent. If false, 409
 *                       when that agent already exists.
 */
export async function importAgentGraph(
  file: File,
  targetAgentId?: string,
  merge: boolean = false
): Promise<AgentImportResponse> {
  const target = backendUrl();

  const params = new URLSearchParams({ merge: String(merge) });
  if (targetAgentId) {
    params.set("target_agent_id", targetAgentId);
  }
  const formData = new FormData();
  formData.append("file", file);

  const res = await authFetch(`${target}/agents/import?${params}`, {
    method: "POST",
    body: formData,
  });

  if (!res.ok) {
    let message = `HTTP ${res.status}: ${res.statusText}`;
    try {
      const err = await res.json();
      message = err.detail ?? err.message ?? message;
    } catch { /* ignore parse errors */ }
    throw new Error(message);
  }

  return res.json() as Promise<AgentImportResponse>;
}

export async function deleteAgent(
  agentId: string
): Promise<{ deleted: boolean }> {
  return request<{ deleted: boolean }>(`/agents/${agentId}`, {
    method: "DELETE",
    headers: {
      "X-Agent-Permission": "admin"
    }
  });
}

export interface RotateKeyResponse {
  success: boolean;
  agent_id: string;
  api_key: string;
  message: string;
}

export async function rotateAgentKey(
  agentId: string
): Promise<RotateKeyResponse> {
  return request<RotateKeyResponse>(`/agents/${agentId}/rotate-key`, {
    method: "POST",
  });
}

export interface SwarmLink {
  source_id: string;
  source_name: string;
  target_id: string;
  target_name: string;
  grant_id: string;
}

export interface Grant {
  id: string;
  source_kb: string;
  target_kb: string;
  /** The names, also of a knowledge base that the caller cannot open. */
  source_name?: string;
  target_name?: string;
  status: string;
  node_types?: string[] | null;
  relation_types?: string[] | null;
  max_clearance: number;
  expires_at?: string | null;
  reason?: string | null;
}

export function listGrants(): Promise<Grant[]> {
  return request<Grant[]>("/federation/grants");
}

export function requestGrant(body: {
  source_kb: string;
  target_kb: string;
  node_types?: string[];
  relation_types?: string[];
  max_clearance?: number;
  expires_at?: string;
}): Promise<Grant> {
  return request<Grant>("/federation/grants", { method: "POST", body: JSON.stringify(body) });
}

/** Without `expires_at`, the end that was asked for applies. */
export function approveGrant(id: string, decision: { expires_at?: string } = {}): Promise<Grant> {
  return request<Grant>(`/federation/grants/${id}/approve`, { method: "POST", body: JSON.stringify(decision) });
}

export function denyGrant(id: string): Promise<Grant> {
  return request<Grant>(`/federation/grants/${id}/deny`, { method: "POST" });
}

export function revokeGrant(id: string): Promise<Grant> {
  return request<Grant>(`/federation/grants/${id}`, { method: "DELETE" });
}

export interface Hit {
  type: "node" | "episode";
  id: string;
  kind: string;
  text: string;
  label?: string;
  score: number;
}

/** What is stored about this, without a language model. */
export async function recall(agentId: string, query: string, limit = 20): Promise<Hit[]> {
  const body = JSON.stringify({ agent_id: agentId, query, limit });
  return (await request<{ results: Hit[] }>("/recall", { method: "POST", body })).results;
}

export interface KnowledgePR {
  id: string;
  source_kb: string;
  target_kb: string;
  title: string;
  status: string;
  created_at: string;
  diff?: { nodes: { source_id: string; target_id: string; action: string; label: string }[]; edges: unknown[] };
}

export function listKprs(targetKb: string): Promise<KnowledgePR[]> {
  return request<KnowledgePR[]>(`/federation/kpr?target_kb=${encodeURIComponent(targetKb)}`);
}

export function getKpr(id: string): Promise<KnowledgePR> {
  return request<KnowledgePR>(`/federation/kpr/${id}`);
}

export function createKpr(body: {
  source_kb: string;
  target_kb: string;
  node_ids: string[];
  title: string;
}): Promise<KnowledgePR> {
  return request<KnowledgePR>("/federation/kpr", { method: "POST", body: JSON.stringify(body) });
}

export function decideKpr(id: string, decision: "approve" | "reject" | "revert"): Promise<KnowledgePR> {
  return request<KnowledgePR>(`/federation/kpr/${id}/${decision}`, { method: "POST" });
}

/** Approved grants, in the shape the agent views draw as links. */
export async function listSwarmLinks(): Promise<SwarmLink[]> {
  // The names are a courtesy: a KB the caller cannot list keeps its id.
  const [grants, agents] = await Promise.all([listGrants(), getAgents().catch(() => [] as Agent[])]);
  const nameOf = (id: string) => agents.find((agent) => agent.id === id)?.name ?? id;
  return grants
    .filter((grant) => grant.status === "approved")
    .map((grant) => ({
      source_id: grant.target_kb,
      source_name: nameOf(grant.target_kb),
      target_id: grant.source_kb,
      target_name: nameOf(grant.source_kb),
      grant_id: grant.id,
    }));
}

export async function deleteSwarmLink(link: SwarmLink): Promise<void> {
  await revokeGrant(link.grant_id);
}

export interface WhoAmI {
  id: string;
  name?: string;
  kind: string;
  org_role: string;
  clearance_level: number;
  default_kb?: string | null;
  /** What the person may do in the organization. */
  org_actions?: string[];
  /** Whether there is any audit log the person may read. */
  may_audit?: boolean;
}

export function whoAmI(): Promise<WhoAmI> {
  return request<WhoAmI>("/auth/whoami");
}

export interface Principal {
  id: string;
  name?: string;
  email?: string;
  kind: string;
  org_role: string;
  clearance_level: number;
  disabled: boolean;
}

export async function listPrincipals(): Promise<Principal[]> {
  const res = await request<{ principals: Principal[] }>("/principals");
  return res.principals;
}

/** Applies in every knowledge base, at once. */
export function setClearance(principalId: string, level: number): Promise<unknown> {
  return request(`/principals/${principalId}/clearance`, { method: "PUT", body: JSON.stringify({ clearance_level: level }) });
}

export function disablePrincipal(principalId: string): Promise<unknown> {
  return request(`/principals/${principalId}`, { method: "DELETE" });
}

/** The old keys stay revoked, so the answer holds a new one. */
export function enablePrincipal(principalId: string): Promise<{ api_key: string }> {
  return request(`/principals/${principalId}/enable`, { method: "POST" });
}

export interface Group {
  id: string;
  name: string;
  members: { id: string; name?: string }[];
  /** On how many knowledge bases the group has a role. */
  knowledge_bases: number;
}

export async function listGroups(): Promise<Group[]> {
  return (await request<{ groups: Group[] }>("/groups")).groups;
}

export function createGroup(name: string): Promise<{ id: string; name: string }> {
  return request("/groups", { method: "POST", body: JSON.stringify({ name }) });
}

export function deleteGroup(id: string): Promise<unknown> {
  return request(`/groups/${id}`, { method: "DELETE" });
}

export function addToGroup(groupId: string, principalId: string): Promise<unknown> {
  return request(`/groups/${groupId}/members/${principalId}`, { method: "PUT" });
}

export function removeFromGroup(groupId: string, principalId: string): Promise<unknown> {
  return request(`/groups/${groupId}/members/${principalId}`, { method: "DELETE" });
}

/** Replaces every key of the caller, which ends their sessions as well. */
export function rotateOwnKey(): Promise<{ api_key: string }> {
  return request("/auth/rotate", { method: "POST" });
}

export interface Usage {
  complete: boolean;
  days: { day: string; written: number; asked: number }[];
  people: { id: string | null; name?: string | null; written: number; asked: number; last_day: string }[];
}

export function getUsage(agentId: string, days: number): Promise<Usage> {
  return request<Usage>(`/analytics/usage?agent_id=${encodeURIComponent(agentId)}&days=${days}`);
}

export function createUser(body: {
  name: string;
  email?: string;
  clearance_level: number;
}): Promise<{ id: string; api_key: string }> {
  return request("/users", { method: "POST", body: JSON.stringify(body) });
}

export function createServiceAccount(
  agentId: string,
  body: { name: string; role: string; clearance_level: number }
): Promise<{ id: string; api_key: string }> {
  return request(`/agents/${agentId}/service-accounts`, { method: "POST", body: JSON.stringify(body) });
}

export interface Member {
  id: string;
  name?: string;
  role: string;
  kind?: string;
  /** Null for a group, whose members have their own. */
  clearance_level?: number | null;
  disabled?: boolean;
}

export async function listMembers(agentId: string): Promise<Member[]> {
  const res = await request<{ members: Member[] }>(`/agents/${agentId}/members`);
  return res.members;
}

export function setMemberRole(agentId: string, principalId: string, role: string): Promise<unknown> {
  return request(`/agents/${agentId}/members/${principalId}`, { method: "PUT", body: JSON.stringify({ role }) });
}

export function removeMember(agentId: string, principalId: string): Promise<unknown> {
  return request(`/agents/${agentId}/members/${principalId}`, { method: "DELETE" });
}

export interface SleepPass {
  status: string;
  ms: number;
  [key: string]: unknown;
}

export interface SleepReport {
  id: string;
  status: string;
  started_at: string;
  finished_at: string;
  passes: Record<string, SleepPass>;
  tokens?: Record<string, number>;
}

/** Null if the knowledge base has never slept. */
export async function getSleepReport(agentId: string): Promise<SleepReport | null> {
  try {
    return await request<SleepReport>(`/agents/${agentId}/sleep/report`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export function runSleep(agentId: string): Promise<SleepReport> {
  return request<SleepReport>(`/agents/${agentId}/sleep`, { method: "POST" });
}

export interface ModelVersion {
  id: string;
  provider: string;
  base_model: string;
  status: string;
  created_at: string;
  fine_tuned_model?: string;
  promoted_at?: string;
  eval_result?: string;
  error?: string;
}

export interface FineTuneProvider {
  id: string;
  configured: boolean;
  env_var: string;
}

export function listFineTuneProviders(): Promise<FineTuneProvider[]> {
  return request<FineTuneProvider[]>("/finetune/providers");
}

export function listModelVersions(agentId: string): Promise<ModelVersion[]> {
  return request<ModelVersion[]>(`/finetune/jobs?agent_id=${encodeURIComponent(agentId)}`);
}

export function refreshModelVersion(id: string): Promise<ModelVersion> {
  return request<ModelVersion>(`/finetune/jobs/${id}`);
}

export function createModelVersion(body: {
  agent_id: string;
  provider: string;
  base_model: string;
  data_clearance: number;
}): Promise<ModelVersion> {
  return request<ModelVersion>("/finetune/jobs", { method: "POST", body: JSON.stringify(body) });
}

export interface EvalItem {
  question: string;
  expected: string;
}

/** Answers every question with both models, so it can take minutes. */
export function evaluateModelVersion(id: string, items: EvalItem[]): Promise<ModelVersion> {
  return request<ModelVersion>(`/finetune/jobs/${id}/evaluate`, { method: "POST", body: JSON.stringify({ items }) });
}

export function cancelModelVersion(id: string): Promise<ModelVersion> {
  return request<ModelVersion>(`/finetune/jobs/${id}/cancel`, { method: "POST" });
}

export function promoteModelVersion(id: string): Promise<ModelVersion> {
  return request<ModelVersion>(`/finetune/jobs/${id}/promote`, { method: "POST" });
}

export function rollbackModel(agentId: string): Promise<unknown> {
  return request(`/finetune/rollback?agent_id=${encodeURIComponent(agentId)}`, { method: "POST" });
}

// ---- Synthesizer -----------------------------------------------------------

export async function synthesize(config: {
  agent_id: string;
  strategy: string;
  max_samples?: number;
  min_path_length?: number;
  min_confidence?: number;
  output_format?: string;
}): Promise<SynthesizeResult> {
  return request<SynthesizeResult>("/synthesize", {
    method: "POST",
    body: JSON.stringify(config),
  });
}

export async function downloadDataset(datasetId: string): Promise<Blob> {
  const res = await authFetch(`${BASE_URL}/synthesize/download/${datasetId}`);
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}: ${res.statusText}`);
  }
  return res.blob();
}

export async function generateAgenticDataset(opts: {
  agentId?: string;
  numSamples?: number;
  concurrency?: number;
}): Promise<{ blob: Blob; filename: string }> {
  const params = new URLSearchParams();
  if (opts.agentId) params.set("agent_id", opts.agentId);
  if (opts.numSamples != null) params.set("num_samples", String(opts.numSamples));
  if (opts.concurrency != null) params.set("concurrency", String(opts.concurrency));
  const query = params.toString();
  const res = await authFetch(`${BASE_URL}/synthesize/generate_dataset${query ? `?${query}` : ""}`);
  if (!res.ok) {
    let message = `HTTP ${res.status}: ${res.statusText}`;
    try {
      const err = await res.json();
      message = err.detail ?? message;
    } catch { /* ignore */ }
    throw new Error(message);
  }
  const disposition = res.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="([^"]+)"/);
  const filename = match?.[1] ?? "spaider_toolcall_training.jsonl";
  const blob = await res.blob();
  return { blob, filename };
}

export async function exportChatML(agentId?: string): Promise<{ blob: Blob; filename: string }> {
  const params = agentId ? `?agent_id=${encodeURIComponent(agentId)}` : "";
  const res = await authFetch(`${BASE_URL}/synthesize/export${params}`);
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}: ${res.statusText}`);
  }
  const disposition = res.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="([^"]+)"/);
  const filename = match?.[1] ?? (agentId ? `spaider_${agentId}_training.jsonl` : "spaider_multiverse_training.jsonl");
  const blob = await res.blob();
  return { blob, filename };
}

export async function exportDpo(agentId: string): Promise<{ blob: Blob; filename: string }> {
  const res = await authFetch(`${BASE_URL}/synthesize/dpo?agent_id=${encodeURIComponent(agentId)}`);
  if (!res.ok) {
    // The 422 guardrail carries an actionable explanation (e.g. "graph has no
    // usage signal yet") — surface it instead of a bare status code.
    let detail = `HTTP ${res.status}: ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) detail = body.detail;
    } catch {
      // non-JSON error body — keep the status line
    }
    throw new Error(detail);
  }
  const disposition = res.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="([^"]+)"/);
  const filename = match?.[1] ?? `spaider_${agentId}_dpo.jsonl`;
  const blob = await res.blob();
  return { blob, filename };
}

// ---- Swarm -----------------------------------------------------------------


export interface SwarmIntelligenceResponse {
  answer: string;
  source_node_ids: string[];
  agents_involved: string[];
}

export async function swarmIntelligenceQuery(
  query: string,
  agentIds?: string[]
): Promise<SwarmIntelligenceResponse> {
  return request<SwarmIntelligenceResponse>("/swarm/query", {
    method: "POST",
    body: JSON.stringify({ query, agent_ids: agentIds ?? null }),
  });
}

// ---- Audit log (workflow events) -------------------------------------------------------

type WorkflowSummaryResponse = {
  workflow_id: string;
  agent_id: string;
  first_event: string;
  last_event: string;
  event_count: number;
  last_type?: string | null;
  source?: string | null;
  by_name?: string | null;
};

type WorkflowListResponse = {
  workflows: WorkflowSummaryResponse[];
  total: number;
  next?: string | null;
  source?: string;
  complete?: boolean;
};

type WorkflowEventResponse = {
  event_id: string;
  workflow_id: string;
  agent_id: string;
  event_type: string;
  payload?: Record<string, unknown>;
  timestamp: string;
  by_name?: string | null;
};

type WorkflowEventsResponse = {
  workflow_id: string;
  events: WorkflowEventResponse[];
  total: number;
  source?: string;
  complete?: boolean;
};

/** `complete` is false when the audit store could not answer and this is only what Kafka still holds. */
export type WorkflowRunList = {
  runs: WorkflowRun[];
  complete: boolean;
  /** Pass it as `before` to get older runs. Null at the end. */
  next: string | null;
};

export async function getWorkflowRuns(agentId?: string, before?: string): Promise<WorkflowRunList> {
  const params = new URLSearchParams();
  if (agentId) params.set("agent_id", agentId);
  if (before) params.set("before", before);
  const query = params.toString();
  const res = await request<WorkflowListResponse>(`/replay/workflows${query ? `?${query}` : ""}`);
  return {
    runs: res.workflows.map((run) => ({
      id: run.workflow_id,
      workflow_id: run.workflow_id,
      agent_id: run.agent_id,
      started_at: run.first_event,
      finished_at: run.last_event,
      event_count: run.event_count,
      last_type: run.last_type,
      source: run.source,
      by_name: run.by_name,
    })),
    complete: res.complete !== false,
    next: res.next ?? null,
  };
}

export type ReplayEventList = { events: ReplayEvent[]; complete: boolean };

export async function getReplayEvents(runId: string): Promise<ReplayEventList> {
  const res = await request<WorkflowEventsResponse>(
    `/replay/workflows/${encodeURIComponent(runId)}/events`
  );

  return {
    events: res.events.map((ev) => ({
      id: ev.event_id,
      timestamp: ev.timestamp,
      type: ev.event_type,
      agent_id: ev.agent_id,
      metadata: ev.payload ?? {},
      by_name: ev.by_name,
    })),
    complete: res.complete !== false,
  };
}

// ---- Service Health --------------------------------------------------------

export interface ServiceHealthResponse {
  app: string;
  version: string;
  environment: string;
  // Fix 3 (type): explicit union so callers can derive aggregate status correctly
  // "disabled" means switched off on purpose (the Lite profile), not broken.
  services: Record<string, "ok" | "unavailable" | "disabled">;
  healthy: boolean;
  status?: "ok" | "degraded" | "down";
}

/**
 * Swarm Pulse — live worker presence discovered via Redis heartbeat keys.
 * Mirrors the backend response of GET /api/v1/swarm/health.
 *
 * active_agents: IDs of workers that refreshed their presence key within
 *                the last 15 s (TTL-based ephemeral discovery).
 * total:         convenience count — equals active_agents.length.
 */
export interface SwarmHealthResponse {
  active_agents: string[];
  total: number;
}

// Fix 1: /health lives at the backend root, not /api/v1.
// Reached via the Next.js Route Handler at /api/health (app/api/health/route.ts).
// Fix 2: caller passes AbortSignal so in-flight requests can be cancelled.
// Fix 5: non-ok responses throw "Health check failed: <reason>", not "Backend unreachable".
export async function getServiceHealth(
  signal?: AbortSignal
): Promise<ServiceHealthResponse> {
  const res = await authFetch("/api/health", { signal, cache: "no-store" });
  if (!res.ok) {
    let message = res.statusText;
    try {
      const body = await res.json();
      message = body.detail ?? body.error ?? res.statusText;
    } catch {
      // ignore parse error — keep statusText
    }
    throw new Error(`Health check failed: ${message}`);
  }
  return res.json() as Promise<ServiceHealthResponse>;
}

/**
 * Swarm Pulse health — discovers live swarm workers via Redis heartbeat keys.
 * Calls GET /api/v1/swarm/health (proxied through Next.js rewrite).
 *
 * Accepts an AbortSignal so the caller can cancel in-flight requests
 * on component unmount or when a new poll cycle starts.
 *
 * Returns { active_agents: [], total: 0 } on a non-ok response rather
 * than throwing, so a Redis hiccup never takes down the whole panel.
 */
export async function getSwarmHealth(
  signal?: AbortSignal
): Promise<SwarmHealthResponse> {
  const res = await authFetch(`${BASE_URL}/swarm/health`, {
    signal,
    cache: "no-store",
  });
  if (!res.ok) {
    // Non-fatal: return an empty state so the panel shows "standby"
    // rather than an unhandled error banner.
    return { active_agents: [], total: 0 };
  }
  return res.json() as Promise<SwarmHealthResponse>;
}

// ---- System Settings -------------------------------------------------------

export interface SystemSettings {
  auto_reflection: boolean;
}

export async function getSystemSettings(): Promise<SystemSettings> {
  return request<SystemSettings>("/system/settings");
}

export async function setReflectionEnabled(
  enabled: boolean
): Promise<SystemSettings> {
  return request<SystemSettings>("/system/settings/reflection", {
    method: "POST",
    body: JSON.stringify({ enabled }),
  });
}

// ---- Per-agent memory mode (off | on) --------------------------------------

export async function getMemoryMode(agentId: string): Promise<"off" | "on"> {
  const res = await request<{ data?: { memory_mode?: string } }>(
    `/agents/${encodeURIComponent(agentId)}/memory-mode`
  );
  return (res.data?.memory_mode as "off" | "on") ?? "on";
}

export async function setMemoryMode(
  agentId: string,
  mode: "off" | "on"
): Promise<"off" | "on"> {
  const res = await request<{ data?: { memory_mode?: string } }>(
    `/agents/${encodeURIComponent(agentId)}/memory-mode`,
    { method: "POST", body: JSON.stringify({ memory_mode: mode }) }
  );
  return (res.data?.memory_mode as "off" | "on") ?? mode;
}

// ---- Per-agent supersession (archive off | working on) ---------------------

export async function getSupersession(agentId: string): Promise<boolean> {
  const res = await request<{ data?: { supersede?: boolean } }>(
    `/agents/${encodeURIComponent(agentId)}/supersession`
  );
  return res.data?.supersede ?? false;
}

export async function setSupersession(
  agentId: string,
  supersede: boolean
): Promise<boolean> {
  const res = await request<{ data?: { supersede?: boolean } }>(
    `/agents/${encodeURIComponent(agentId)}/supersession`,
    { method: "POST", body: JSON.stringify({ supersede }) }
  );
  return res.data?.supersede ?? supersede;
}

// ---- Per-agent hibernation cadence (autonomous consolidation) --------------

export interface ConsolidationConfig {
  interval_hours: number; // 0 = off
  last_consolidated_at: string | null;
}

export async function getConsolidationConfig(
  agentId: string
): Promise<ConsolidationConfig> {
  const res = await request<{ data?: ConsolidationConfig }>(
    `/agents/${encodeURIComponent(agentId)}/consolidation`
  );
  return {
    interval_hours: res.data?.interval_hours ?? 0,
    last_consolidated_at: res.data?.last_consolidated_at ?? null,
  };
}

export async function setConsolidationConfig(
  agentId: string,
  intervalHours: number
): Promise<number> {
  const res = await request<{ data?: { interval_hours?: number } }>(
    `/agents/${encodeURIComponent(agentId)}/consolidation`,
    { method: "POST", body: JSON.stringify({ interval_hours: intervalHours }) }
  );
  return res.data?.interval_hours ?? intervalHours;
}

export interface ConsolidationReport {
  pruned: number;
  fused: number;
  decayed: number;
  proposed: number;
}

export async function consolidateNow(
  agentId: string
): Promise<ConsolidationReport> {
  const res = await request<{ data?: ConsolidationReport }>(
    `/agents/${encodeURIComponent(agentId)}/consolidate-now`,
    { method: "POST" }
  );
  return (
    res.data ?? { pruned: 0, fused: 0, decayed: 0, proposed: 0 }
  );
}

// ---- Reviews: what waits for a person to decide ----------------------------

export type ReviewAction = "accept" | "reject" | "keep-both" | "revert" | "erase";
export type ReviewMode = "off" | "contributors" | "everyone";
export type ReviewList = "open" | "decided" | "automatic";

export interface RelatedStatement {
  ref: string;
  text: string;
  source?: string | null;
  /** The memory already says exactly this. */
  same: boolean;
  /** Both can hardly be true, going by the wording. */
  conflicts?: boolean;
  written_at?: string | null;
  written_by?: string | null;
  approved_at?: string | null;
  approved_by?: string | null;
}

export interface Review {
  id: string;
  agent_id: string;
  /** `check` is somebody's answer to "Still true?". */
  kind: "text" | "graph" | "episodes" | "dispute" | "check";
  status: "open" | "applying" | "accepted" | "rejected" | "reverted" | "kept_both" | "outdated" | "automatic";
  source?: string | null;
  clearance: number;
  /** How many current statements it contradicts, going by the wording. */
  conflicts?: number | null;
  created_by_name?: string | null;
  created_at: string;
  decided_by_name?: string | null;
  decided_at?: string | null;
  via?: string | null;
  reason?: string | null;
  /** Why the last attempt to accept it failed. */
  error?: string | null;
  erased: boolean;
  statements: string[];
  against?: string[];
  /** Who wrote each of `against`, and when. Only for those who decide. */
  against_written?: { by_name?: string | null; at?: string | null }[];
  /** What the server lets this person do with it now. */
  actions: ReviewAction[];
  result?: {
    replaced?: string[];
    kept?: string[];
    disputes?: string[];
    restored?: string[];
    left_as_is?: string[];
    still_replaced?: string[];
  } | null;
  // Lists shorten long statements, a single proposal is complete.
  truncated?: boolean;
  statement_count?: number;
  related?: RelatedStatement[];
  rejected_before?: number;
}

export interface ReviewPage {
  may_decide: boolean;
  reviews: Review[];
  more: boolean;
}

export interface OldFact {
  id: string;
  text: string;
  written_at?: string | null;
  written_by?: string | null;
  source?: string | null;
  last_used_at?: string | null;
}

export interface StillTrue {
  /** 0 if this knowledge base does not ask. */
  after_days: number;
  total: number;
  facts: OldFact[];
  may_decide: boolean;
  may_change: boolean;
}

/** Facts that nobody wrote, confirmed or used for a long time. */
export function listOldFacts(agentId: string): Promise<StillTrue> {
  return request<StillTrue>(`/reviews/still-true?agent_id=${encodeURIComponent(agentId)}`);
}

export function setAskAfter(agentId: string, days: number): Promise<unknown> {
  return request(`/reviews/still-true?agent_id=${encodeURIComponent(agentId)}`, {
    method: "PUT",
    body: JSON.stringify({ after_days: days }),
  });
}

export function answerStillTrue(agentId: string, factId: string, holds: boolean): Promise<Review> {
  return request<Review>(`/reviews/still-true/${factId}?agent_id=${encodeURIComponent(agentId)}`, {
    method: "POST",
    body: JSON.stringify({ still_true: holds, via: "studio" }),
  });
}

export function listReviews(agentId: string, status: ReviewList, before?: string): Promise<ReviewPage> {
  const params = new URLSearchParams({ agent_id: agentId, status, limit: "25" });
  if (before) params.set("before", before);
  return request<ReviewPage>(`/reviews?${params}`);
}

export function getReview(id: string): Promise<Review> {
  return request<Review>(`/reviews/${encodeURIComponent(id)}`);
}

export interface WaitingReviews {
  waiting: number;
  knowledge_bases: { agent_id: string; waiting: number }[];
}

export function countReviews(): Promise<WaitingReviews> {
  return request<WaitingReviews>("/reviews/count");
}

/** Comes back at once: the model may take longer than the Studio's proxy waits. */
export function acceptReview(id: string, replaces: string[] = []): Promise<Review> {
  return request<Review>(`/reviews/${encodeURIComponent(id)}/accept`, {
    method: "POST",
    body: JSON.stringify({ replaces, wait: false, via: "studio" }),
  });
}

export function rejectReview(id: string, reason?: string): Promise<Review> {
  return request<Review>(`/reviews/${encodeURIComponent(id)}/reject`, {
    method: "POST",
    body: JSON.stringify({ reason: reason || null, via: "studio" }),
  });
}

export function keepBothReview(id: string): Promise<Review> {
  return request<Review>(`/reviews/${encodeURIComponent(id)}/keep-both`, {
    method: "POST",
    body: JSON.stringify({ via: "studio" }),
  });
}

export function undoReview(id: string): Promise<Review> {
  return request<Review>(`/reviews/${encodeURIComponent(id)}/revert`, {
    method: "POST",
    body: JSON.stringify({ via: "studio" }),
  });
}

export function getReviewMode(agentId: string): Promise<{ mode: ReviewMode; may_change: boolean }> {
  return request(`/reviews/mode?agent_id=${encodeURIComponent(agentId)}`);
}

export function setReviewMode(agentId: string, mode: ReviewMode): Promise<{ mode: ReviewMode }> {
  return request(`/reviews/mode?agent_id=${encodeURIComponent(agentId)}`, {
    method: "PUT",
    body: JSON.stringify({ mode }),
  });
}
