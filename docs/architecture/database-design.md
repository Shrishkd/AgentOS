# PostgreSQL data model

All primary keys are UUIDs. Tenant-owned rows carry a non-null `tenant_id` FK. For tenant-owned parents, define `UNIQUE (tenant_id, id)` and reference both columns in children. For step, attempt and checkpoint references in a run, extend that pattern with `run_id` to prevent cross-run references. Every row has `created_at timestamptz`; mutable rows also have `updated_at`. Use database time for ownership and deadlines, integer token counts and fixed-point decimal currency with an explicit currency code.

```mermaid
erDiagram
    tenants ||--o{ users : contains
    tenants ||--o{ agents : owns
    tenants ||--o{ audit_events : audits
    agents ||--o{ agent_versions : versions
    agent_versions ||--o{ version_tools : permits
    tool_registry ||--o{ version_tools : grants
    agent_versions ||--o{ runs : pins
    users ||--o{ runs : submits
    runs ||--o{ steps : records
    runs ||--o{ attempts : tries
    runs ||--o{ checkpoints : resumes
    runs ||--o{ run_events : orders
    runs ||--o{ outbox_events : signals
    runs ||--o| worker_leases : fences
    workers ||--o{ attempts : executes
    workers o|--o{ worker_leases : holds
    steps ||--o| approvals : proposes
    users o|--o{ approvals : decides
    steps ||--o{ usage_records : incurs
    tool_registry o|--o{ steps : invokes
```

| Table | Purpose and principal fields | Constraints / access paths |
| --- | --- | --- |
| tenants | Tenant boundary, slug, concurrency and submission quotas, last admission time | Unique slug, positive quotas. Index last admission time and ID for scheduler. |
| users | Local membership for verified identity, issuer, subject, role, enabled | Unique (tenant, issuer, subject). One identity may belong to several tenants. |
| audit_events | Tenant-wide security history for registry edits, approval decisions, grants and administrative access. Stores actor identity, action, object ID, outcome and request ID. | Append only. Index (tenant, created_at, id) and request ID. Persist alongside successful changes, and record denied requests independently of rolled-back commands. |
| agents | Stable tenant-owned name, description and whether the router may choose the agent | Unique (tenant, name). Only the description and routing flag change after creation. |
| agent_versions | Agent FK, version number, publication state, instructions, provider/model, limits JSONB | Unique (agent, number). Allocate under agent lock. Configuration is immutable after publication. |
| tool_registry | Tenant-owned immutable tool version, implementation key, name, version, input schema JSONB, risk, permission, timeout, byte limit, idempotency mode, enabled | Unique (tenant, name, version). Disable separately from immutable behavior. |
| version_tools | Grant from a particular agent version to a particular tool version | Unique (agent_version, tool_version). Freeze grants on publication. |
| runs | Version FK, submitter FK, key and normalized request hash, input/output JSONB, state, revision, priority, enqueue/due/deadline times, terminal reason, and the schedule that started it | Unique (tenant, submission_key). A scheduled run's key names its schedule and time. Deleting a schedule clears only schedule_id. Index (tenant, created_at, id) for listing, partial indexes on queued priority/enqueue time, due retries and nonterminal deadlines. |
| attempts | One claim of a run, attempt number, worker session FK, generation, started/ended times and reason | Unique (run, number) and (run, generation). Attempts can span several durable steps. |
| workers | Global worker boot/session identity, capacity, heartbeat, draining flag | Register a fresh UUID on restart. Index heartbeat. Expose tenant-filtered projections to clients. |
| worker_leases | Single reusable fence per run, owner session FK, generation, heartbeat, expires_at | Unique run. Index expiry and owner for recovery and capacity. Clear owner on release and retain generation. |
| steps | One logical action, ordinal, kind, status, tool version FK if applicable, validated input/result JSONB, stable operation key, dispatch status and request metadata | Unique (run, ordinal) and operation key. A retry reuses the row. Mark dispatch intent before I/O and complete under the current fence. |
| checkpoints | Versioned resume cursor, boundary kind, next ordinal, minimal continuation JSONB and event sequence | Unique (run, event_seq). Append only. Index (run, event_seq descending). |
| run_events | Ordered state, step and approval history, event kind, redacted payload, actor, trace ID | Unique (run, seq). Allocate monotonic sequence under run lock, including events within a single transition. |
| mcp_servers | Tenant-owned MCP server name, endpoint URL, optional secret reference, discovery status, protocol era and version, and the discovered tools | Unique (tenant, name). The API may register a server and request discovery. Only the worker role writes discovery results. Added tools are tool_registry versions that pin the server's settings. |
| webhooks | Tenant-owned receiver URL, description, subscribed events, output choice, enabled flag and the reason a receiver stopped it | Indexed by (tenant, created_at, id). Workers may only disable one, after a 410 answer. |
| webhook_secrets | X25519-sealed signing secret per webhook, key ID and, after rotation, the time the previous secret stops signing | At most one current secret per webhook. The API role may write but not read the ciphertext. |
| webhook_deliveries | One event for one webhook: run and event sequence, status, attempts, next attempt, last answer or error, and the exact signed body | Queued in the transaction that changes the run or records a budget alert. A budget event has no run and carries its body from the start. A partial index on next_attempt_at serves the pending queue. Finished rows are deleted after 30 days. |
| schedules | Tenant-owned name, agent, optional pinned version, cron expression, IANA time zone, input, priority, overlap rule, enabled flag and next run time | Unique (tenant, name). A partial index on next_run_at serves due schedules, which workers lock with SKIP LOCKED. Paused schedules have no next time. |
| schedule_fires | What happened at one scheduled time: started with its run, skipped with a reason, or missed. Run now adds manual rows | Unique (schedule, scheduled time) for scheduled rows. Written in the transaction that starts the run and moves the schedule. Deleted with the schedule, and after 90 days. |
| routes | A request in plain language: prompt, submitter, key and request hash, status (`pending`, `routed`, `unmatched` or `failed`), how the agent was chosen, the chosen agent version and run, the reason, the agents considered, the failure, and the routing model call's usage, claim and attempts | Unique (tenant, submission_key), and unique run. The routed run's submission key names the route, and both commit with the decision. A partial index on created_at serves pending routes, which workers claim with SKIP LOCKED. The routing call's usage counts toward the budget with the same states as usage_records. |
| workspace_budgets | One per tenant: monthly limit in USD, up to four alert thresholds, enforcement (`notify` or `block`) and who last changed it | Primary key tenant. Workers read it before each priced model call. Spending is summed from usage_records and routing calls, so there is no counter to drift. |
| budget_alerts | One alert sent in a UTC month: threshold percent, the limit and spending when it was reached, and the enforcement then | Unique (tenant, month, threshold, limit), so each alert is recorded and sent once per limit. Written in the transaction whose usage reached it. |
| workspace_secrets | Tenant-owned secret name, X25519-sealed value, key ID, version, updater | Unique (tenant, name). The API role may write the sealed value but select only metadata. Only the worker role reads the sealed value. |
| approvals | Step FK, canonical action digest, state, expiry, deciding member FK, decision time and reason | Unique step. Index (tenant, state, created_at). A pending proposal can resolve once. |
| outbox_events | Durable dispatch intent, run FK, message kind, available_at, publish claim token/expiry, publish attempts, published_at | Index (available_at, id) for unpublished rows. UUID is stable across publication retries. |
| usage_records | One provider invocation, step FK, invocation number, provider/model, reservation, actual input/output tokens, price snapshot, estimated cost, latency, request ID and outcome | Unique (step, invocation_number). Index (tenant, created_at) including status and costs, which serves month-to-date budget sums. Retain uncertain reservations until reconciled. |

## Writes, isolation and retention

Submission locks the tenant and idempotency key as a pair before checking for a replay. Independent keys can proceed concurrently while the tenant has enough free pending slots for every possible in-flight database connection. Near the limit, admission takes an exclusive tenant advisory lock and checks the count in a fresh snapshot. That check waits for shared admissions to commit and serializes the last available slots. The run, its first two history events and its queue wakeup commit together.

Run transitions, events, checkpoints, lease changes and dispatch intent share a transaction when they describe the same boundary. Transactions that change capacity acquire tenant, run and worker locks in that order. Acquiring a lease increments generation even on the same worker. Use restrictive foreign key deletion for history, published versions and audit records. An ordinary user cannot hard-delete these records.

Enforce row-level security on tenant-owned tables using transaction-local verified tenant context for both reads and writes. Use a non-owner API role without bypass privileges and force RLS on tenant tables. Global scheduler scans and outbox operations use a separate narrowly privileged service identity. Public queries cannot select the global worker table directly. [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)

Alembic revisions create parent tables and unique keys before dependent FKs, then install indexes and RLS. Exercise migrations against PostgreSQL from an empty database and from the last released revision, including attempted cross-tenant and cross-run inserts. Start with retained history. Introduce pruning only with a documented replay window, submission-key retention contract and a verified backup.
