/** User-facing guidance: providers, example inputs and plain-language failure explanations. */
import type { RoutingProblem, SchemaProperty, ToolDefinition } from "./api";

export type Provider = "mock" | "builtin" | "openai-compatible";

export const PROVIDERS: { id: Provider; title: string; detail: string; model: string }[] = [
  {
    id: "mock",
    title: "Mock model",
    detail: "Free and deterministic. Answers with the input, or calls a granted tool when the input asks for one.",
    model: "deterministic",
  },
  {
    id: "openai-compatible",
    title: "Real model",
    detail: "Ollama, OpenAI or another Chat Completions server. A worker must serve the exact model name.",
    model: "",
  },
  {
    id: "builtin",
    title: "Built-in receipt",
    detail: "No model or tools. Returns a SHA-256 receipt of the input to exercise queues and workers.",
    model: "receipt",
  },
];

/** Valid arguments for each deployed tool, used to build example run inputs. */
export const TOOL_EXAMPLES: Record<string, Record<string, unknown>> = {
  text_length: { text: "strawberry" },
  calculator: { expression: "17 * (3 + 4)" },
  inventory_lookup: { category: "hardware", limit: 3 },
  web_search: { query: "Durable execution" },
  http_get: { url: "https://www.rfc-editor.org/rfc/rfc2606.txt" },
  save_report: { title: "Weekly update", sections: ["All scheduled jobs completed."] },
  current_time: { timezone: "Asia/Tokyo" },
  wikipedia_summary: { title: "Write-ahead logging" },
};

const MODEL_PROMPTS: Record<string, string> = {
  text_length: "Use the text_length tool to count the characters in strawberry.",
  calculator: "Use the calculator tool to compute 17 * (3 + 4).",
  inventory_lookup: "Use the inventory_lookup tool to list three hardware items.",
  web_search: "Use the web_search tool to find pages about durable execution.",
  http_get: "Use the http_get tool to read https://www.rfc-editor.org/rfc/rfc2606.txt and summarize it.",
  save_report: "Use the save_report tool to save a weekly update saying all scheduled jobs completed.",
  current_time: "Use the current_time tool to tell me the time in Tokyo.",
  wikipedia_summary: "Use the wikipedia_summary tool to explain write-ahead logging in two sentences.",
};

/** Valid placeholder values for a workspace tool's required inputs, from its JSON schema. */
export function sampleArguments(schema: ToolDefinition["input_schema"] | undefined): Record<string, unknown> {
  const sample = (p: SchemaProperty): unknown => {
    if (p.enum?.length) return p.enum[0];
    if (p.type === "boolean") return true;
    if (p.type === "integer" || p.type === "number") {
      const low = p.minimum ?? -Infinity,
        high = p.maximum ?? Infinity;
      return low <= 1 && 1 <= high ? 1 : Number.isFinite(low) ? low : high;
    }
    return "example";
  };
  const required = new Set(schema?.required ?? []);
  return Object.fromEntries(
    Object.entries(schema?.properties ?? {})
      .filter(([name]) => required.has(name))
      .map(([name, p]) => [name, sample(p)]),
  );
}

export interface Example {
  label: string;
  input: Record<string, unknown>;
}

/** Inputs that exercise a version: one per granted tool, a plain request, and, when the
 * version allows several calls per turn, one input that uses up to three tools at once.
 * Workspace HTTP tools get arguments built from the definitions passed in. */
export function inputExamples(
  provider: string,
  tools: string[],
  perTurn = 1,
  definitions: Record<string, ToolDefinition | undefined> = {},
): Example[] {
  if (provider === "builtin") return [{ label: "Any JSON", input: { text: "hello" } }];
  const several = perTurn > 1 ? tools.slice(0, Math.min(3, perTurn)) : [];
  const args = (name: string) => TOOL_EXAMPLES[name] ?? sampleArguments(definitions[name]?.input_schema);
  if (provider === "mock") {
    const examples: Example[] = [{ label: "Echo the input", input: { text: "hello" } }];
    for (const name of tools)
      examples.push(
        name === "text_length"
          ? { label: "Count text", input: { count_text: "strawberry" } }
          : { label: "Call " + name, input: { tool_call: { name, arguments: args(name) } } },
      );
    if (several.length > 1)
      examples.push({
        label: "Call " + several.length + " tools at once",
        input: { tool_calls: several.map((name) => ({ name, arguments: args(name) })) },
      });
    return examples;
  }
  const prompts = several.filter((name) => MODEL_PROMPTS[name]);
  return [
    { label: "Ask a question", input: { request: "Explain what a checkpoint is in one sentence." } },
    ...tools
      .filter((name) => MODEL_PROMPTS[name])
      .map((name) => ({ label: "Use " + name, input: { request: MODEL_PROMPTS[name] } })),
    ...(prompts.length > 1
      ? [
          {
            label: "Use " + prompts.length + " tools at once",
            input: { request: "Answer each part, calling the tools together: " + prompts.join(" ") },
          },
        ]
      : []),
  ];
}

const FAILURES: Record<string, string> = {
  approval_rejected: "A reviewer rejected the protected tool call.",
  approval_expired: "Nobody decided on the protected tool call before its approval window closed.",
  approval_mismatch: "The approved action no longer matches what the agent tried to run.",
  cost_budget_exhausted: "The version's cost limit would be exceeded. Raise the cost limit.",
  deadline_elapsed: "The run reached its time limit. Raise the version's timeout.",
  token_budget_exhausted: "The version's token limit was used up. Raise the token limit.",
  step_limit_exceeded:
    "The agent needed more model and tool steps than the version allows. Each tool call and each model turn is a step, so one tool call takes three. Raise the step limit.",
  pricing_unavailable:
    "The version has a cost limit, or the workspace budget stops spending at its limit, but the worker has no token prices configured.",
  workspace_budget_exhausted:
    "The workspace's monthly budget could not cover this model call, and the budget stops spending at its limit. An administrator can raise it under Usage & analytics.",
  provider_timeout: "The model did not answer in time. Raise AGENTOS_MODEL_TIMEOUT_SECONDS for slow local models.",
  provider_unavailable: "The worker could not reach the model server. Check that it is running and reachable from Docker.",
  provider_rate_limited: "The model server kept rate-limiting requests.",
  provider_request_rejected: "The model server rejected the request. Check the model name and API key.",
  provider_usage_missing: "The model server did not report token usage, which AgentOS requires.",
  provider_usage_overrun:
    "The model wrote more tokens than reserved. For Ollama, set AGENTOS_MODEL_TOKEN_PARAMETER=max_tokens.",
  provider_response_too_large: "The model response exceeded 1 MiB.",
  output_limit_exceeded: "The answer hit the output cap. Raise AGENTOS_MODEL_OUTPUT_CAP or ask for a shorter answer.",
  invalid_model_response: "The model returned a malformed answer or tool call. Try a model with better tool support.",
  model_refused: "The model refused the request.",
  model_outcome_unknown: "A worker stopped after the model replied but before saving it. The call is kept as unknown.",
  lease_attempts_exhausted: "Workers stopped during this run three times.",
  tool_not_permitted: "The agent called a tool this version is not granted, or the tool is disabled.",
  too_many_tool_calls:
    "The model proposed more tool calls in one turn than this version allows. Raise its tool calls per turn.",
  unknown_timezone: "The current_time tool did not recognize the time zone. Use an IANA name such as Asia/Kolkata.",
  invalid_tool_arguments: "The agent called a tool with arguments that do not match its schema.",
  invalid_expression: "The calculator could not evaluate the expression.",
  tool_timeout: "The tool did not finish in time.",
  tool_output_too_large: "The tool returned more data than its output limit.",
  tool_destination_denied:
    "The tool's host is not on this deployment's allow-list (AGENTOS_TOOL_HOSTS), or it resolved to a private address.",
  tool_http_unavailable: "The tool could not reach its web service.",
  tool_http_busy: "The web service was overloaded or rate-limiting requests, even after one retry for reads.",
  tool_http_response: "The web service sent an unusable reply, such as a redirect, a server error or malformed JSON.",
  tool_secret_missing:
    "The HTTP tool names a workspace secret that does not exist. Add it under Tools, Workspace secrets.",
  tool_secret_unreadable:
    "The worker could not open the tool's secret, for example after the key pair changed. Set its value again.",
  mcp_unauthorized: "The MCP server refused the credentials. Check the secret and how the server expects it.",
  mcp_version_unsupported: "The MCP server speaks a protocol version AgentOS does not support.",
  mcp_protocol_error: "The MCP server replied in a way that does not follow the Model Context Protocol.",
  mcp_list_failed: "The MCP server returned an error when asked for its tools.",
  mcp_call_rejected:
    "The MCP server rejected the call, for example because the tool was removed or its inputs changed. Discover it again.",
  tool_outcome_unknown:
    "A worker stopped after sending a POST but before saving the reply. AgentOS never sends a write twice, so check the service before running it again.",
  tool_storage_unavailable: "The tool's sample database is unavailable.",
  webhook_destination_denied:
    "The receiver's host is no longer allowed, or it resolved to an address AgentOS may not contact, such as a private one for a public host.",
  webhook_timeout: "The receiver did not answer within 15 seconds. It should acknowledge first and work afterwards.",
  webhook_unavailable: "AgentOS could not connect to the receiver, for example because nothing was listening.",
  webhook_http_status: "The receiver answered with a status other than 2xx. Redirects are not followed.",
  receiver_gone:
    "The receiver answered 410 Gone, so deliveries stopped. Resume the webhook when the receiver is ready again.",
  webhook_secret_unavailable:
    "The worker could not open the signing secret, for example after the key pair changed. Rotate the secret.",
  webhook_disabled: "The webhook was paused or stopped when this event was due, so it was not sent.",
  inconsistent_step_history: "The saved step history is inconsistent, so the run stopped instead of guessing.",
};

/** Why the router cannot choose an agent now. */
export const ROUTING_PROBLEMS: Record<RoutingProblem, string> = {
  routing_off: "Routing is turned off for this agent.",
  no_published_version: "It has no published version yet.",
  structured_input:
    "Its newest published version uses the mock or built-in provider, which take structured input rather than requests in words.",
  model_unserved: "No healthy worker serves its model.",
};

/** Why a request started no run. */
export const ROUTE_FAILURES: Record<string, string> = {
  no_agents: "No agent could take the request when a worker looked at it.",
  budget_exhausted: "The workspace's monthly budget is used up and stops real-model runs until it resets.",
  quota_exceeded: "The workspace's pending run limit was reached. Try again when runs have finished.",
  version_unavailable: "The chosen version was deactivated before its run could start.",
  expired: "No worker picked the request up within 10 minutes, so it was not started late.",
  routing_attempts_exhausted: "Workers stopped while routing this request three times.",
};

export function explainFailure(code: string | null | undefined): string | null {
  return code ? (FAILURES[code] ?? null) : null;
}
