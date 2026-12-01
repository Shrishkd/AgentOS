# AgentOS

AgentOS is a self-hosted runtime for long-running AI agents. You publish an agent with instructions, a model, tool permissions, and execution limits. Each run uses that exact version and leaves a record of its inputs, model calls, tool results, approvals, and final outcome in PostgreSQL.

The runtime addresses a problem that shows up as soon as an agent can take action: a worker can crash after an external service accepts a request, or a run can spend hours waiting for a reviewer. AgentOS checkpoints completed steps, binds approvals to the proposed tool arguments, and records uncertain outcomes when repeating an external call could duplicate its effect. The dashboard, HTTP API, and CLI all operate on the same run history. [Execution guarantees](docs/adr/004-execution-guarantees.md)

## Run it locally

You need Git, Docker with Linux containers and Compose v2, and Python 3.12 for the demo script. The built-in receipt agent and deterministic mock model work without a model server or provider API key.

```sh
git clone https://github.com/Shrishkd/AgentOS.git
cd AgentOS
docker compose up -d --build --wait
python scripts/demo.py
```

The demo creates sample agents, installs tools, submits runs, and adds a weekday schedule. Open the [dashboard](http://127.0.0.1:8080) and enter the tenant ID and token it printed. For a first walkthrough, open **Approvals**, inspect the proposed tool arguments, approve the demo request, and follow the corresponding run in **Runs**. With a [real model](docs/operations/model-runtime.md) configured, open **Ask** and type a request such as "What's the weather in Tokyo right now?": the router chooses the agent that fits, and its answer appears on the same page. The [interactive API reference](http://127.0.0.1:8080/docs) runs on the same port.

Local tokens last 30 minutes by default. For eight-hour tokens, set `AGENTOS_LOCAL_TOKEN_MINUTES=480` in the root `.env`. The setting applies to tokens issued afterwards, so run `python scripts/demo.py token` for a new one.

**Optional CLI.** Install it from the repository root. Replace `TENANT_ID` with the ID printed above, then paste the token at the login prompt.

```sh
python -m pip install ./cli
agentos login --url http://127.0.0.1:8080 --tenant TENANT_ID
agentos run "Demo receipt" --text "Hello"
agentos ask "What's the weather in Tokyo right now?"   # with a real model
agentos schedules list
```

Run `docker compose down` to stop the local stack while retaining its data and credentials in Docker volumes. For manual tenant setup or a worker backed by Ollama or another OpenAI-compatible endpoint, see the [first-run walkthrough](docs/operations/first-run.md) and [model configuration guide](docs/operations/model-runtime.md).

## How a run works

1. **Publish a version.** Choose a provider and model, grant specific tool versions, and set limits for steps, tokens, time, and optionally cost. Editing an agent later leaves previously submitted runs pinned to their published versions.
2. **Submit, ask, or schedule.** The API accepts a tenant-scoped request with an idempotency key. PostgreSQL records the run and the intent to dispatch it together. You can also describe what you need in plain language: a worker's model chooses the published agent that fits and starts an ordinary run of it. Cron schedules support named time zones, a pinned version or the latest published version, and a history of each scheduled occurrence.
3. **Claim and execute.** A publisher reads pending dispatch records and sends wakeups through NATS JetStream. A worker claims eligible work in PostgreSQL under a lease, calls the model and granted tools, and checkpoints progress. A replacement worker can recover committed progress after a lease expires.
4. **Review and observe.** A protected tool call waits for a decision on its exact arguments. Operators can also pause a run at a step boundary, resume it, or follow its ordered events. Signed webhooks report outcomes, approval waits, and budget thresholds to other systems.

## Architecture and stack

```mermaid
flowchart LR
    Clients[Dashboard / CLI / API clients] --> API[FastAPI]
    API --> DB[(PostgreSQL)]
    API --> Redis[(Redis rate limits)]
    DB --> Publisher[Outbox publisher]
    Publisher --> Broker[NATS JetStream]
    Broker --> Worker[Worker pool]
    Worker -->|Claims, leases, checkpoints| DB
    Worker --> Models[Model providers]
    Worker --> Tools[Built-in, HTTP and MCP tools]
```

| Component | Implementation and responsibility |
| --- | --- |
| Control plane | Python 3.12, FastAPI, and Pydantic validate requests and expose tenant-scoped APIs. SQLAlchemy and asyncpg handle database access. Alembic manages migrations. |
| Storage and dispatch | PostgreSQL 17 owns versions, queues, leases, checkpoints, usage, and approvals. Redis handles short-lived submission counters. JetStream wakes workers when work becomes available. |
| Execution | Python workers run model and tool steps, process schedules, and deliver webhooks. HTTP tools use configured hosts and typed inputs. Remote Model Context Protocol (MCP) tools can be discovered, imported, and granted by version. |
| User interfaces | React, TypeScript, Vite, and TanStack Query power the dashboard. The installable Python CLI uses the standard library and supports scripting and CI. |
| Operations | Docker Compose runs the stack. The optional observability overlay adds Prometheus metrics, Grafana dashboards, and OpenTelemetry traces in Jaeger. |

**Workspace controls.** Tenant roles and PostgreSQL row-level security scope access. The API encrypts workspace credentials with a public key, and workers decrypt them when dispatching authorized tool calls. Monthly budgets can alert at spending thresholds or block additional paid model work. [Security model](docs/architecture/security.md) · [Tool approvals](docs/operations/tool-approvals.md) · [Budgets](docs/operations/budgets.md)

## Development and operations

The runtime and migrations live in `backend/`, the web app in `dashboard/`, and the command-line package in `cli/`. The `scripts/` directory contains the demo, integration checks, and failure-recovery exercises. For a development check with Docker running and `uv` installed, run the backend and CLI tests from `backend/`:

```sh
uv run --locked pytest -q tests integration ../cli/tests
```

To inspect a local run across services, start the observability overlay from the repository root:

```sh
docker compose -f compose.yaml -f compose.observability.yaml up -d --build --wait
```

Open [Grafana](http://127.0.0.1:3000) for execution metrics or [Jaeger](http://127.0.0.1:16686) for traces. Use the same two Compose files with `down` to stop the overlay. Production deployment has a separate runbook covering HTTPS, credential provisioning, worker draining, PostgreSQL backups, and recovery.

| To learn more | Guides |
| --- | --- |
| Build and automate workflows | [API contract](docs/api.md) · [CLI](docs/operations/cli.md) · [Ask in plain language](docs/operations/routing.md) · [Schedules](docs/operations/schedules.md) · [Webhooks](docs/operations/webhooks.md) |
| Connect external services | [HTTP tools and secrets](docs/operations/http-tools.md) · [MCP servers](docs/operations/mcp-servers.md) |
| Understand execution guarantees | [Run lifecycle](docs/architecture/execution-lifecycle.md) · [Database design](docs/architecture/database-design.md) · [Crash recovery](docs/architecture/crash-recovery.md) |
| Test, deploy, and troubleshoot | [Local development](docs/operations/local-development.md) · [Observability](docs/operations/observability.md) · [Production and recovery](docs/operations/production.md) · [Benchmark results](benchmarks/results.md) |
