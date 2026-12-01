import { useInfiniteQuery, useQuery } from "@tanstack/react-query";

export interface Workspace {
  id: string;
  slug: string;
  role: string;
  concurrency_limit: number;
  pending_limit: number;
  submissions_per_minute: number;
}
export interface Session {
  tenant: string;
  token: string;
  key: string;
  workspace: Workspace;
}
export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}
export interface Agent {
  id: string;
  name: string;
  description: string;
  /** Whether the router may choose this agent for requests in plain language. */
  routable: boolean;
  created_at: string;
}
export interface Version {
  id: string;
  number: number;
  state: string;
  instructions: string;
  provider: string;
  model: string;
  limits: {
    max_steps: number;
    max_tokens: number;
    timeout_seconds: number;
    max_cost_usd: number | null;
    max_tool_calls_per_turn?: number;
  };
  tool_version_ids: string[];
}
export interface Run {
  id: string;
  agent_version_id: string;
  status: string;
  priority: number;
  created_at: string;
  updated_at: string;
  input: unknown;
  output: unknown;
  failure_reason: string | null;
  retry_at: string | null;
  agent_id?: string | null;
  agent_name?: string | null;
  /** The schedule that started the run, while it exists. */
  schedule_id?: string | null;
  schedule_name?: string | null;
  /** The request the router chose this run's agent for. */
  route_id?: string | null;
}
/** An agent the router could choose from. score is set when matching words decided. */
export interface RouteCandidate {
  agent_id: string;
  name: string;
  version_id: string;
  version: number;
  score: number | null;
}
/** A request in plain language and what became of it. */
export interface Route {
  id: string;
  status: "pending" | "routed" | "unmatched" | "failed";
  prompt: string;
  priority: number;
  /** model: the worker's model chose. keywords: words matched, because no model could choose. */
  method: "model" | "keywords" | null;
  agent_id: string | null;
  agent_name: string | null;
  agent_version_id: string | null;
  agent_version_number: number | null;
  run_id: string | null;
  run_status: string | null;
  reason: string | null;
  failure: string | null;
  candidates: RouteCandidate[];
  /** The routing model call, if one was made. It counts toward the workspace budget. */
  model: string | null;
  usage_status: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  estimated_cost: string | null;
  model_error: string | null;
  created_at: string;
  decided_at: string | null;
}
export type RoutingProblem = "routing_off" | "no_published_version" | "structured_input" | "model_unserved";
/** An agent, and whether the router can choose it now. */
export interface RoutingAgent {
  agent_id: string;
  name: string;
  description: string;
  routable: boolean;
  version_id: string | null;
  version_number: number | null;
  provider: string | null;
  model: string | null;
  tools: string[];
  eligible: boolean;
  problem: RoutingProblem | null;
}
export interface Usage {
  input_tokens: number;
  output_tokens: number;
  estimated_cost_usd: string;
  unknown: number;
  reserved: number;
  unpriced: number;
}
export interface SchemaProperty {
  type?: string;
  description?: string;
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
}
export interface HttpParameter {
  name: string;
  type: "string" | "integer" | "number" | "boolean";
  description: string;
  required: boolean;
  choices?: string[] | null;
  max_length?: number;
  minimum?: number | null;
  maximum?: number | null;
}
/** How an HTTP tool sends a workspace secret. Only the secret's name is part of the definition. */
export interface HttpAuth {
  type: "bearer" | "header" | "query";
  secret: string;
  name?: string | null;
}
export interface ToolDefinition {
  description: string;
  risk: "low" | "high";
  timeout_seconds?: number;
  max_output_bytes?: number;
  implementation?: string;
  idempotency?: string;
  input_schema: { properties?: Record<string, SchemaProperty>; required?: string[] };
  http?: { method: "GET" | "POST"; url: string; parameters: HttpParameter[]; auth?: HttpAuth };
  /** Pinned settings of a tool imported from an MCP server. */
  mcp?: { server: string; url: string; tool: string; read_only: boolean; era?: string | null; auth?: HttpAuth };
}
/** A tool an MCP server listed, as discovery stored it for review. */
export interface McpDiscoveredTool {
  name: string | null;
  title: string | null;
  description: string;
  input_schema: ToolDefinition["input_schema"] | null;
  read_only_hint: boolean;
  destructive_hint: boolean;
  /** Why the tool cannot be imported, if it cannot. */
  problem: string | null;
}
export interface McpServer {
  id: string;
  name: string;
  url: string;
  auth: HttpAuth | null;
  status: "requested" | "syncing" | "ready" | "failed";
  requested_at: string;
  synced_at: string | null;
  sync_error: string | null;
  era: "modern" | "legacy" | null;
  protocol_version: string | null;
  server_info: { name?: string; version?: string } | null;
  tools: McpDiscoveredTool[];
  created_at: string;
}
/** A workspace secret's metadata. The API never returns a value. */
export interface Secret {
  id: string;
  name: string;
  version: number;
  created_at: string;
  updated_at: string;
  /** False when the secret was saved with an earlier key pair and must be set again. */
  current: boolean;
  used_by: string[];
}
export type WebhookEvent =
  | "run.succeeded"
  | "run.failed"
  | "run.cancelled"
  | "run.timed_out"
  | "run.waiting_for_approval"
  | "budget.threshold_reached"
  | "budget.limit_reached";
/** What happened at one scheduled time: a started run, or why none started. */
export interface ScheduleFire {
  id?: string;
  scheduled_for: string;
  /** True for a run started with Run now. */
  manual: boolean;
  outcome: "started" | "skipped" | "missed";
  reason: "overlap" | "version_unavailable" | "budget_exhausted" | "quota_exceeded" | null;
  run_id: string | null;
  run_status: string | null;
  created_at: string;
}
/** Runs an agent on a five-field cron expression in an IANA time zone. */
export interface Schedule {
  id: string;
  name: string;
  agent_id: string;
  agent_name: string;
  /** Null follows the agent's newest published version at each run. */
  agent_version_id: string | null;
  agent_version_number: number | null;
  cron: string;
  timezone: string;
  /** The cron expression in words, without the time zone. */
  description: string;
  input: Record<string, unknown>;
  priority: number;
  overlap: "skip" | "allow";
  enabled: boolean;
  /** Null while the schedule is paused. */
  next_run_at: string | null;
  created_at: string;
  updated_at: string;
  last_fire: ScheduleFire | null;
}
export interface SchedulePreview {
  cron: string;
  timezone: string;
  description: string;
  next_runs: string[];
}
/** The workspace budget an administrator set. Amounts are decimal strings in USD. */
export interface BudgetSettings {
  monthly_limit_usd: string;
  /** Percentages of the limit that alert. The limit itself always alerts. */
  alert_thresholds: number[];
  /** block also refuses real-model runs and stops model calls once the limit is reached. */
  enforcement: "notify" | "block";
  created_at: string;
  updated_at: string;
  updated_by: string;
}
export interface BudgetAlert {
  id: string;
  threshold_percent: number;
  limit_usd: string;
  spent_usd: string;
  enforcement: "notify" | "block";
  created_at: string;
}
/** This UTC month's spending, compared with the budget when one is set. */
export interface BudgetStatus {
  budget: BudgetSettings | null;
  period_start: string;
  period_end: string;
  /** Counted against the limit: reported cost plus the reserved worst case of unconfirmed calls. */
  spent_usd: string;
  unconfirmed_usd: string;
  in_flight_usd: string;
  unpriced_calls: number;
  remaining_usd: string | null;
  exhausted: boolean;
  blocking: boolean;
  days: { day: string; spent_usd: string }[];
  /** This month's alerts, newest first. */
  alerts: BudgetAlert[];
}
/** One attempt history entry. Retries keep the same id, which receivers see as webhook-id. */
export interface WebhookDelivery {
  id: string;
  webhook_id: string;
  event: WebhookEvent | "webhook.test";
  run_id: string | null;
  status: "pending" | "delivered" | "failed";
  attempts: number;
  next_attempt_at: string;
  last_attempt_at: string | null;
  response_status: number | null;
  error: string | null;
  delivered_at: string | null;
  created_at: string;
  /** The exact signed body, returned only when one delivery is read. */
  body?: string | null;
}
export interface Webhook {
  id: string;
  url: string;
  description: string;
  events: WebhookEvent[];
  include_output: boolean;
  enabled: boolean;
  /** Set when the receiver answered 410 Gone and deliveries stopped. */
  disabled_reason: "receiver_gone" | null;
  created_at: string;
  updated_at: string;
  secret_created_at: string | null;
  /** False when the secret was sealed with an earlier key pair and must be rotated. */
  secret_current: boolean;
  previous_secret_expires_at: string | null;
  pending: number;
  last_delivery: Pick<
    WebhookDelivery,
    "id" | "event" | "status" | "attempts" | "error" | "response_status" | "created_at" | "next_attempt_at"
  > | null;
  /** Present only in the response that created the webhook or rotated its secret. */
  secret?: string;
}
export interface WebhookHosts {
  hosts: string[];
  local_hosts: string[];
  events: WebhookEvent[];
}
export interface Tool {
  id: string;
  name: string;
  version: number;
  enabled: boolean;
  definition?: ToolDefinition;
}
export const isHttpTool = (t: Tool) => t.definition?.implementation === "http_v1";
export const isMcpTool = (t: Tool) => t.definition?.implementation === "mcp_v1";
/** The newest version of each tool name, in first-seen order. New grants use this one. */
export function latestTools(tools: Tool[]): Tool[] {
  const latest = new Map<string, Tool>();
  for (const t of tools) {
    const seen = latest.get(t.name);
    if (!seen || t.version > seen.version) latest.set(t.name, t);
  }
  return [...latest.values()];
}
export interface CatalogTool extends ToolDefinition {
  name: string;
  version: number;
  permission: string;
}
export interface ModelOption {
  provider: "builtin" | "mock" | "openai-compatible";
  model: string;
  workers: number;
  slots: number;
}
export const states = [
  "CREATED",
  "QUEUED",
  "RUNNING",
  "WAITING_FOR_APPROVAL",
  "RETRY_WAIT",
  "PAUSE_REQUESTED",
  "PAUSED",
  "CANCEL_REQUESTED",
  "SUCCEEDED",
  "FAILED",
  "TIMED_OUT",
  "CANCELLED",
];
export const canWrite = (s: Session) => ["developer", "admin"].includes(s.workspace.role);
export const isAdmin = (s: Session) => s.workspace.role === "admin";
export const TERMINAL = ["SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"];

/** Seconds until the bearer token's exp claim, or null when the token carries none. */
export function tokenSecondsLeft(token: string, now = Date.now()): number | null {
  try {
    const part = token.split(".")[1].replaceAll("-", "+").replaceAll("_", "/");
    const exp = JSON.parse(atob(part.padEnd(part.length + ((4 - (part.length % 4)) % 4), "="))).exp;
    return typeof exp === "number" ? Math.floor(exp - now / 1000) : null;
  } catch {
    return null;
  }
}

export async function request<T>(
  s: Pick<Session, "tenant" | "token">,
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", "Bearer " + s.token);
  if (init.body) headers.set("Content-Type", "application/json");
  const response = await fetch("/v1/tenants/" + encodeURIComponent(s.tenant) + path, {
    ...init,
    headers,
    cache: "no-store",
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(data?.error?.message ?? `Request failed (HTTP ${response.status}).`);
  }
  // 204 No Content, as from a DELETE, has no body to parse.
  return response.status === 204 ? (undefined as T) : response.json();
}

/** interval may depend on the latest data, for example to stop polling once something has finished. */
export function useResource<T>(
  s: Session,
  path: string,
  interval: number | false | ((data: T | undefined) => number | false) = 10000,
) {
  return useQuery({
    queryKey: [s.key, path],
    queryFn: ({ signal }) => request<T>(s, path, { signal }),
    refetchInterval: typeof interval === "function" ? (query) => interval(query.state.data) : interval,
    retry: false,
  });
}

export function usePages<T>(s: Session, path: string, interval = 10000) {
  return useInfiniteQuery({
    queryKey: [s.key, path, "pages"],
    initialPageParam: "",
    queryFn: ({ signal, pageParam }) =>
      request<Page<T>>(
        s,
        path +
          (path.includes("?") ? "&" : "?") +
          "limit=25" +
          (pageParam ? "&cursor=" + encodeURIComponent(pageParam) : ""),
        { signal },
      ),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    refetchInterval: interval,
    retry: false,
  });
}

export const short = (id: string) => id.slice(0, 8);
export const time = (v: string) =>
  new Date(v).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
export const number = (n: number) => n.toLocaleString();
/** Elapsed time between two timestamps, compact: 850 ms, 4.2 s, 3 min 12 s, 2 h 5 min. */
export function duration(from: string, to: string) {
  const ms = Math.max(0, Date.parse(to) - Date.parse(from));
  if (ms < 1000) return ms + " ms";
  const s = ms / 1000;
  if (s < 60) return s.toFixed(1) + " s";
  if (s < 3600) return Math.floor(s / 60) + " min " + Math.round(s % 60) + " s";
  return Math.floor(s / 3600) + " h " + Math.round((s % 3600) / 60) + " min";
}
export const money = (v: string | number) =>
  Number(v).toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 8 });
export function navigate(path: string) {
  history.pushState(null, "", path);
  dispatchEvent(new PopStateEvent("popstate"));
}
