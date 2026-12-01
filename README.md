# AgentOS

AgentOS is a runtime for long-running AI agents. It pins each run to an immutable agent version, records every model and tool step in PostgreSQL so a run survives worker crashes and can be paused and resumed, and holds protected actions for human approval.

Agents call built-in tools, HTTP tools on allowed hosts and tools from remote MCP servers, with credentials sealed in workspace secrets. Runs start on demand, from the command line or on a schedule. Signed webhooks report finished runs and budget alerts, and a monthly budget can stop real-model spending at its limit.

The production Compose release serves HTTPS, drains workers during upgrades, routes operational alerts and recovers interrupted runs from PostgreSQL base backups and archived WAL. [Deployment and recovery runbook](docs/operations/production.md) · [Performance measurements](benchmarks/results.md)

## Quick start

You need Docker with Compose v2 and Python 3.12 or newer. The same commands work in PowerShell, bash and zsh. Run them from this directory, using `python3` where `python` is not available.

```sh
docker compose -f compose.yaml -f compose.observability.yaml up -d --build --wait
python scripts/demo.py
```

The demo script creates a `demo` tenant with an admin login, installs every built-in tool, adds sample agents and a weekday schedule, and starts a few runs. One run waits for your approval. It prints a tenant ID and a 30-minute access token. Open the [dashboard](http://127.0.0.1:8080), paste both, and tick **Keep me connected in this browser tab** to survive reloads. When the token expires, `python scripts/demo.py token` prints a new one.

If a worker serves a real model, the script also creates an agent that uses it. [Connect Ollama or another model server](docs/operations/model-runtime.md)

In the dashboard:

- **Overview** shows this week's runs, the success rate, active work, pending approvals and capacity.
- **Agents** creates an agent and guides you through its first version: provider, model, limits and tool grants. The model sees only granted tools and decides which one each step needs. **Start run** offers example inputs for each granted tool.
- **Runs** follow a live timeline. They show the answer, each model and tool step, and a plain-language explanation when something fails. A run can be paused between steps and resumed from its last checkpoint.
- **Schedules** start an agent's runs at set times in a chosen time zone, such as every weekday at 09:00, and record what happened at each time.
- **Approvals** holds protected tool calls until a reviewer approves or rejects the exact arguments.
- **Tools** installs and disables tools. **Usage & analytics** charts runs by outcome and token use per model, and this month's spending against the workspace budget.
- **Webhooks** sends a signed notification to another system when a run finishes or waits for approval, or when spending reaches a budget alert.
- **System health** is available before sign-in.

[Dashboard](http://127.0.0.1:8080) · [Manual setup and API walkthrough](docs/operations/first-run.md) · [API reference](http://127.0.0.1:8080/docs) · [Grafana](http://127.0.0.1:3000) · [Jaeger](http://127.0.0.1:16686)

To work from a terminal or a CI job, install the command-line client with `pip install ./cli`. `agentos run "Demo receipt" --text "Hello"` waits for a run and prints its answer, `agentos schedules list` shows what runs when, and `agentos listen` shows webhooks arriving as runs finish. [Use the command line](docs/operations/cli.md)

Stop the stack with `docker compose down`. Data and passwords stay in Docker volumes. `docker compose down -v` erases them.

## Design and operations

Workers resume interrupted model runs from committed checkpoints. The recovery suite kills service processes at known boundaries and verifies the replacement worker's output, attempts and usage. [Recovery walkthrough](docs/operations/worker-failure-runbook.md#verify-checkpoint-recovery)

| Start here | What to review |
| --- | --- |
| [Inspect an execution](docs/operations/observability.md) | Resume a live event stream, trace a retry across workers and reconcile token and cost totals |
| [Review a protected action](docs/operations/tool-approvals.md) | Install a tenant tool, inspect a pending report in the approval inbox and verify the resulting effect |
| [Receive webhooks](docs/operations/webhooks.md) | Get a signed notification when a run finishes or waits for a reviewer, verify it and follow retries |
| [Schedule runs and pause them](docs/operations/schedules.md) | Run an agent on a cron schedule in any time zone, see what each time did, and pause a run between steps |
| [Use the command line](docs/operations/cli.md) | Run and schedule agents, follow and pause runs, review tool calls and receive webhooks from a terminal or CI job |
| [Set a monthly budget](docs/operations/budgets.md) | Cap a workspace's model spending each month, get alerts as it grows and optionally stop real-model runs at the limit |
| [Connect an MCP server](docs/operations/mcp-servers.md) | Discover a remote MCP server's tools, add the ones agents may use and see how each call is checked |
| [Define an HTTP tool](docs/operations/http-tools.md) | Let agents call a web service on an allowed host, with typed inputs, versions and approval for writes |
| [Technical specification](docs/architecture/overview.md) | System boundaries, guarantees and the path of a run |
| [Execution lifecycle](docs/architecture/execution-lifecycle.md) | State transitions, scheduling and transaction boundaries |
| [Crash recovery](docs/architecture/crash-recovery.md) | What happens when a worker dies before or after an external call |
| [Database design](docs/architecture/database-design.md) | Tables, tenant isolation, constraints and indexes |
| [API contract](docs/api.md) | Registering an agent, submitting work and following its history |
| [Threat model](docs/architecture/security.md) | Who can authorize actions and where untrusted data enters |
| [Implementation backlog](docs/backlog.md) | Dependencies, acceptance tests, the phase handoffs and the features added since |

The highest-impact decision to review is how to handle a tool that times out after accepting a request. The design preserves the operation identity and records an unresolved outcome when the tool cannot safely deduplicate or reconcile the request. [Execution guarantees](docs/adr/004-execution-guarantees.md)
