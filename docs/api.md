# Initial HTTP contract

All product routes below are relative to `/v1/tenants/{tenant_id}`. Accept a bearer access token, verify the caller's membership in the path tenant, and apply the role check before accessing a resource. IDs are UUIDs and times are UTC RFC 3339 strings. JSON request models reject unknown fields. Responses include a request ID. Cursor lists return `{"items":[],"next_cursor":null}`, sorted by creation time then ID descending, with a default limit of 50 and maximum of 100.

| Method and path | Request | Success |
| --- | --- | --- |
| POST /agents | Developer sends name (1–128 characters), optional description and optional `routable` (default true) | 201 agent with ID, name, description, routable and creation time. Duplicate name returns 409. |
| PATCH /agents/{id} | Developer sends description, routable or both | 200 agent. Versions are immutable, so nothing else about an agent changes. |
| GET /agents, GET /agents/{id} | Viewer, optional list cursor | 200 list or agent with links to its versions and runs. |
| POST /agents/{id}/versions | Developer sends instructions, provider, model, limits and tool version IDs | 201 version with server-assigned number and DRAFT state. Validate provider config, budgets and tenant tool ownership. Limits take `max_steps`, `max_tokens`, `timeout_seconds`, an optional `max_cost_usd` and `max_tool_calls_per_turn` (1 to 8, default 1). |
| GET /agents/{id}/versions, GET /agents/{id}/versions/{version_id} | Viewer | 200 version list or configuration. |
| POST /agents/{id}/versions/{version_id}/publish or /deactivate | Developer, empty body | 200 with resulting publication state. Repeat of same action returns current state. Invalid lifecycle transition returns 409. |
| POST /runs | Developer sends payload below and required Idempotency-Key header | 201 with Location header after durable commit. Identical replay returns 200 and same run ID. |
| GET /runs | Viewer, optional status, agent_id, agent_version_id, cursor, limit | 200 scoped list. Bind cursor to filters and tenant. |
| GET /runs/{id} | Viewer | 200 with version, state, current step, attempt, timestamps, output or failure, usage summary and authorized history links. |
| POST /runs/{id}/cancel | Developer, empty body | 202 while cancellation is pending, 200 if already cancelled, 409 for another terminal state. |
| GET /runs/{id}/events | Viewer, Accept: text/event-stream, optional Last-Event-ID | 200 SSE with persisted per-run sequence as event ID. Read strictly after cursor, then tail the same ordered store. Heartbeats carry no cursor. |
| GET /approvals, GET /approvals/{id} | Viewer, optional state filter on list | 200 with validated action, digest, risk, expiry and decision status. Redact sensitive fields according to role. |
| POST /approvals/{id}/decision | Approver sends decision, action_digest and optional reason | 200 decision receipt. Identical replay returns original receipt. Changed digest or conflicting decision returns 409. |
| GET /workers, GET /usage | Viewer, scoped to tenant | 200 tenant-visible worker activity or usage aggregates. Cross-tenant capacity and workload details are operator-only. |

Phase 1 implements unscoped `GET /health/live` (200, `{"status":"alive"}`) and `GET /health/ready` (200 ready or 503 unavailable). Readiness includes a `checks` object with `postgresql` and `redis` set to `up` or `down`. PostgreSQL must match the application's Alembic head. The gateway also exposes `GET /health/jetstream` as a separate broker probe. API requests receive an `X-Request-ID` UUID. The current API specification is served at `/openapi.json`.

The registry supports version creation, publication and deactivation. Runs support idempotent submission, reads, filters and cancellation. Run history returns an ordered JSON array with `after` (exclusive sequence) and `limit` parameters. A queued cancellation completes immediately. Cancellation of a running receipt returns 202 until the current owner or recovery loop finalizes it. [PowerShell walkthrough](operations/first-run.md)

Phase 7 adds SSE content negotiation on `GET /runs/{id}/events`, `GET /runs/{id}/diagnostics` for failure, attempt, timing and trace metadata, and `GET /usage` for tenant totals. Filter totals by `run_id`, `since` and `until`. Individual invocation records remain available at `GET /runs/{id}/usage`. [Stream events and reconcile usage](operations/observability.md)

Phase 3 implements `GET /workers` as a cursor list of tenant-visible sessions. `GET /runs/{id}/attempts` returns attempts in generation order with worker ID, start/end time and outcome. Both routes require verified membership. A published version with provider `builtin` and model `receipt` executes on the worker pool. [Worker operations](operations/worker-failure-runbook.md)

Phase 5 adds `GET /runs/{id}/checkpoints?after=0&limit=50`. It returns committed boundaries in ascending ordinal order. Each row links the step, pinned version, event sequence and next instruction (`model`, `tool` or `finish`). The run exposes `retry_at` during `RETRY_WAIT`. A `run.checkpoint` history event carries the step ID and next instruction. [Recovery walkthrough](operations/worker-failure-runbook.md#verify-checkpoint-recovery)

Phase 6 implements `GET /tools/catalog`, `GET /tools`, administrator registration with `POST /tools`, and enable/disable with `PATCH /tools/{id}`. List proposals with `GET /approvals?status=pending`, inspect one with `GET /approvals/{id}`, and send `decision` (`approve` or `reject`), `action_digest` and an optional `reason` to `POST /approvals/{id}/decision`. Read saved reports at `GET /reports/{id}`. A tenant administrator defines a workspace HTTP tool with `POST /tools/http`: each changed definition becomes the next version of its name, and an unchanged one returns the existing version with HTTP 200. `GET /tools/http-hosts` lists the hosts the deployment allows. Administrators store a workspace secret with `PUT /secrets/{name}` and `{"value": "..."}` (201 when created, 200 with the next version when replaced) and remove it with `DELETE /secrets/{name}`. `GET /secrets` lists names, versions, the tools that use each one and whether it was saved under the current key. No endpoint returns a value. Administrators connect a remote MCP server with `POST /mcp-servers` (`name`, `url` and optional `auth`), ask for discovery again with `POST /mcp-servers/{id}/discover`, add discovered tools as tool versions with `POST /mcp-servers/{id}/tools` and disconnect with `DELETE /mcp-servers/{id}`. `GET /mcp-servers` lists servers with their discovery status and discovered tools. [Connect an MCP server](operations/mcp-servers.md) [Define an HTTP tool](operations/http-tools.md) All routes use the tenant prefix above. The checkpoint list accepts an exclusive `after_event` sequence, and tool steps expose `dispatch_count` and `last_dispatch_error`. [Review a protected tool call](operations/tool-approvals.md)

Administrators add webhooks with `POST /webhooks` (`url`, `events`, optional `description` and `include_output`). The response holds the signing secret once. `PATCH /webhooks/{id}` changes or pauses one, `DELETE /webhooks/{id}` removes it, `POST /webhooks/{id}/rotate-secret` issues a new secret and `POST /webhooks/{id}/test` queues a test event. `GET /webhooks/{id}/deliveries` lists deliveries with their attempts and results, and `POST /webhooks/{id}/deliveries/{delivery_id}/retry` sends one again. `GET /webhooks/hosts` lists the hosts the deployment allows. Deliveries are signed in the Standard Webhooks format. [Receive webhooks](operations/webhooks.md) The `agentos` command-line client wraps these routes and the run, approval and event routes. [Use the command line](operations/cli.md)

`POST /runs/{id}/pause` pauses a queued or retrying run at once and asks a running one to pause after its current step (202, `PAUSE_REQUESTED`). `POST /runs/{id}/resume` queues a paused run again from its last checkpoint. Developers and administrators create schedules with `POST /schedules` (`name`, `agent_id`, `cron`, `timezone`, optional `agent_version_id`, `input`, `priority` and `overlap`), change or pause them with `PATCH /schedules/{id}`, start one run at once with `POST /schedules/{id}/run` and delete them with `DELETE /schedules/{id}`. Every member can list schedules, read what happened at each time with `GET /schedules/{id}/fires` and check an expression with `GET /schedules/preview`. Runs that a schedule started carry `schedule_id` and `schedule_name`. [Schedule runs and pause them](operations/schedules.md)

Developers and administrators ask in plain language with `POST /routes` (`prompt`, optional `priority`, and an `Idempotency-Key` header). The answer is 202 with a pending route. A worker then chooses the agent, with its model or by matching words, and starts an ordinary run of the agent's newest published version with `{"request": prompt}`. Every member can read requests with `GET /routes` and `GET /routes/{id}`, which carry the chosen agent, the reason, the run and the routing call's usage, and see which agents the router can choose with `GET /routes/candidates`. `PATCH /agents/{id}` changes an agent's `description`, which the router reads, and `routable`, which takes it out of routing. Runs the router started carry `route_id`. [Ask in plain language](operations/routing.md)

`GET /budget` returns this UTC month's model spending, the workspace budget if one is set and the alerts it has sent this month. Any member may read it. A tenant administrator sets the budget with `PUT /budget` (`monthly_limit_usd`, optional `alert_thresholds` and `enforcement`) and removes it with `DELETE /budget`. Alerts are delivered as `budget.threshold_reached` and `budget.limit_reached` webhook events. While a budget with `"enforcement": "block"` is used up, submitting a run of a real-model version returns 429 `budget_exhausted` with `Retry-After` until the month resets, and a model call that could pass the limit fails its run with `workspace_budget_exhausted`. [Set a monthly budget](operations/budgets.md)

## Publish and submit

Model-backed runs expose step and usage history. `GET /runs/{id}/steps?after=0&limit=50` returns logical steps in ordinal order, with typed results or a failure code. `GET /runs/{id}/usage` returns a cursor page of invocations in reverse chronological order. Each entry includes the provider/model, reservation, reported usage when available, estimated USD cost, latency and provider request ID. [Execution examples and accounting rules](operations/model-runtime.md)

After creating the agent, post a version configuration and publish the returned version ID. Example configuration for the deterministic provider:

```json
{
  "instructions": "Summarize the supplied text.",
  "provider": "mock",
  "model": "deterministic",
  "tool_version_ids": [],
  "limits": {"max_steps": 5, "max_tokens": 2048, "timeout_seconds": 60}
}
```

Submit a run with `Idempotency-Key: summarize-42`. The key is an opaque string of 1–128 characters. Priority defaults to 0 and ranges from 0 to 9. The effective deadline is the earlier of the supplied deadline and the version's maximum duration from submission.

```json
{
  "agent_version_id": "00000000-0000-4000-8000-000000000001",
  "input": {"text": "The worker recovered from its last checkpoint."},
  "priority": 0
}
```

```json
{
  "id": "00000000-0000-4000-8000-000000000002",
  "agent_version_id": "00000000-0000-4000-8000-000000000001",
  "status": "QUEUED",
  "created_at": "2026-11-22T10:00:00Z"
}
```

Hash the canonical, validated submission including version, input, priority and caller-supplied deadline after applying stable defaults. Exclude server-generated timestamps. Look up the tenant/key before checking publication state or recomputing a relative deadline for a replay. A unique constraint resolves concurrent inserts. A reused key with a different request yields 409 `idempotency_conflict`.

## Dashboard read models

All three workspace routes require tenant membership. `GET /workspace` returns the tenant slug, verified role and admission limits. `GET /overview` returns all-time run counts, pending approvals and healthy workers with activity in that tenant. `GET /analytics?days=7` returns daily execution totals (runs, succeeded, failed or timed out, finished), terminal durations, model tokens, priced agent usage and tool dispatches over 1–90 UTC calendar days. Execution cohorts use the submission date. Invocation and tool totals use their own creation dates.

`GET /models` lists the provider and model pairs a version can use now, each with the number of healthy workers and execution slots that serve it. The mock and built-in providers run on every worker. An `openai-compatible` model appears only while a healthy worker is configured with that exact name. The response contains per-model totals only, never worker or tenant identities.

Run responses include `agent_id` and `agent_name` for the version's agent, so lists can show which agent ran without another request.

`GET /runs?search=...` matches a run ID prefix or a substring of its agent name and combines with the existing filters and cursor. Tenant worker rows include active run IDs and the latest tenant-visible error outcome and time.

## Errors and event resumption

```json
{"error":{"code":"idempotency_conflict","message":"The key belongs to a different submission.","request_id":"req-123"}}
```

Use 401 for invalid credentials, 403 for insufficient role, 404 for missing or other-tenant objects, 409 for conflicts, 422 for invalid input, 413 for excess payload, 429 with Retry-After for rate limits, and 503 for a required unavailable dependency. A malformed or future event cursor is invalid. An expired history cursor returns 410 before opening the stream. Clients reconnect with the last processed event ID and ignore previously processed sequences. Event data includes type, timestamp and redacted payload.
