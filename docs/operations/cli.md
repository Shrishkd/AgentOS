# Use AgentOS from the command line

The `agentos` command runs and schedules agents and prints their answers, follows, pauses and resumes runs, reviews tool calls, and manages webhooks and the workspace budget. It suits scripts and CI jobs as well as a terminal. It needs Python 3.11 or later and installs no other packages.

## Install and log in

From the repository root:

```powershell
pip install ./cli
agentos login --tenant <tenant-id>
```

`login` asks for the access token without showing it, checks it with the API and saves the login. `python scripts/demo.py` and `python scripts/demo.py token` print a tenant ID and a local token (30 minutes by default, configurable with `AGENTOS_LOCAL_TOKEN_MINUTES`). For a stack on another address, add `--url`, as in `agentos login --url http://127.0.0.1:8091 --tenant <tenant-id>`.

| Platform | Saved login |
| --- | --- |
| Windows | `%APPDATA%\AgentOS\cli.json` |
| Linux and macOS | `~/.config/agentos/cli.json`, readable only by you |

`AGENTOS_CONFIG` names another file. `agentos logout` removes it, and `agentos whoami` shows the workspace, your role and when the token expires.

In CI, skip `login` and set `AGENTOS_URL`, `AGENTOS_TENANT` and `AGENTOS_TOKEN`. Then no token is written to disk. Flags win over these variables, and the variables win over the saved file.

## Run an agent

```powershell
agentos agents
agentos run "Demo assistant (openai/gpt-oss-120b)" --text "Use the calculator to work out 23 * 19."
```

```text
Run 196f6a57-69a7-4f93-9953-1e8259e3ecb2 queued for Demo assistant (openai/gpt-oss-120b) v1.
  running
  succeeded
The product of 23 × 19 is 437.
```

`run` uses the agent's newest published version, prints state changes as they happen and then the answer. Progress goes to standard error and the answer to standard output, so `agentos run ... > answer.txt` keeps only the answer. A run's answer is printed as text. Other output, such as a tool result, is printed as JSON.

| Option | Effect |
| --- | --- |
| `--text TEXT` | Sends `{"text": TEXT}` as the input. |
| `--input JSON` or `--input-file PATH` | Sends a JSON object, from the argument, a file or `-` for standard input. |
| `--agent-version ID` | Runs this version instead of the newest published one. |
| `--no-wait` | Prints the run ID and returns at once. |
| `--timeout SECONDS` | Stops waiting and exits with 4. The run continues. |
| `--key KEY` | Idempotency key. Repeating a submission with the same key returns the same run, which makes retries in scripts safe. |
| `--json` | Prints the whole run as JSON. |

An agent can be named, with any letter case, or given by ID. An agent version ID also works.

If a tool call needs review, `run` says so and how to approve it, then keeps waiting.

| Exit code | Meaning |
| --- | --- |
| 0 | The run succeeded, or the command worked. |
| 1 | The run failed, timed out or was cancelled. The reason is printed. |
| 2 | The command was used wrongly, for example an unknown agent name. |
| 3 | The API refused the request or could not be reached, for example an expired token. |
| 4 | `--timeout` passed before the run finished. |

## Ask in plain language

```powershell
agentos ask "What's the weather in Tokyo right now?"
```

```text
Request 3f1c9a20 sent. Choosing an agent...
Routed to Demo assistant (openai/gpt-oss-120b) v1 by the model openai/gpt-oss-120b: The user asks for current weather, which the Demo assistant can provide using its weather tool.
  running
  succeeded
Tokyo is currently 11.4 °C with a light wind of 4.8 km/h.
```

`ask` lets the router choose the agent, then follows its run like `run` does. Quotes are optional: `agentos ask is it raining in Paris` works too, and `-` reads the request from standard input. It exits 1 when no agent fits the request, and takes `--no-wait`, `--timeout`, `--priority`, `--key` and `--json` (which prints the route and the run). `agentos agents` shows whether routing is on for each agent. [Ask in plain language](routing.md)

## Follow and inspect runs

```powershell
agentos runs --status failed --limit 10
agentos show 196f6a57 --steps
agentos watch 196f6a57
agentos pause 196f6a57
agentos resume 196f6a57
agentos cancel 196f6a57
```

A run can be given by its first characters. `watch` follows a run to its end and prints the answer, like `run`. A dropped event stream is resumed after the last event seen. `pause` stops a queued run at once and a running one after its current step. `resume` continues it from its last checkpoint. [Pause and resume a run](schedules.md#pause-and-resume-a-run)

## Schedule runs

```powershell
agentos schedules preview "0 9 * * 1-5" --tz Asia/Kolkata
agentos schedules add "Morning digest" --agent "Support triage" --cron "0 9 * * 1-5" --tz Asia/Kolkata --text "Summarize yesterday"
agentos schedules list
agentos schedules show "Morning digest"
agentos schedules run "Morning digest"
agentos schedules pause "Morning digest"
agentos schedules resume "Morning digest"
agentos schedules remove "Morning digest"
```

```text
SCHEDULE        WHEN               ZONE          NEXT RUN         LAST TIME                    ID
Morning digest  Weekdays at 09:00  Asia/Kolkata  Dec 07 09:00:00  started 196f6a57 (succeeded)  35aa47ad
```

A schedule can be given by its name or its ID's first characters. `add` follows the agent's newest published version unless `--agent-version` pins one, and skips a time while the previous run is still active unless `--allow-overlap` is given. `show` lists what happened at recent times, and `run` starts one run now and prints its ID. Developers and administrators change schedules. [Schedule runs and pause them](schedules.md)

## Review tool calls

```powershell
agentos approvals
agentos approve 68ddf567 --reason "Checked the report title"
agentos reject 68ddf567 --reason "Not needed this week"
```

An approver or tenant administrator decides. The decision is bound to the exact arguments shown by `approvals`, and the CLI prints them again after deciding.

## Webhooks

Tenant administrators can manage webhooks from the command line too:

```powershell
agentos webhooks add https://hooks.example.com/agentos --event run.failed --event run.timed_out
agentos webhooks list
agentos webhooks test 7c1e
agentos webhooks deliveries 7c1e
agentos webhooks rotate 7c1e
agentos webhooks remove 7c1e
```

`add` and `rotate` print the signing secret once on standard output. `rotate --now` stops signing with the previous secret at once. [Receive webhooks](webhooks.md)

### Receive webhooks on this machine

```powershell
agentos listen
```

```text
Listening on 127.0.0.1:8787. AgentOS delivers to http://host.docker.internal:8787/ through temporary webhook 35aa47ad. Press Ctrl+C to stop.
22:42:39  webhook.test  the endpoint receives and verifies deliveries
22:42:49  run.succeeded             run 196f6a57  Demo assistant (openai/gpt-oss-120b)
22:43:12  run.waiting_for_approval  run f7600a28  Demo report with approval
                                    approve with: agentos approve 68ddf567-31ee-4088-9df8-5a7b966c5d73  (save_report)
22:43:15  run.failed                run f7600a28  Demo report with approval  (approval_rejected)
22:44:02  budget.threshold_reached  80% of $50: $40.03 spent in 2026-12
```

`listen` adds a temporary webhook for every event, sends a test event and checks each delivery's signature and timestamp as a real receiver should. It answers a delivery that fails the check with 401, so AgentOS records a failure. Ctrl+C removes the webhook, and so do Ctrl+Break on Windows and SIGTERM or SIGHUP elsewhere. A listener that was killed, for example by closing its terminal tab, leaves its webhook behind: the next `agentos listen` on the same address removes it, or remove it with `agentos webhooks remove`. `--keep` leaves the webhook in place and prints its secret, until a later `listen` on the same address replaces it.

It needs `host.docker.internal` in `AGENTOS_WEBHOOK_LOCAL_HOSTS`, which the local Compose stack sets. For AgentOS on another machine, give an address it can reach with `--forward-url` and `--bind 0.0.0.0`, and allow that host.

## Budget

```powershell
agentos budget
agentos budget set 50 --alert 50 --alert 80 --stop
agentos budget remove
```

```text
Month       December 2026 (UTC), resets Jan 01 00:00 UTC
Spent       $41.20 of $50.00 (82%)  [###################-----]
Remaining   $8.80
Alerts at   50%, 80%, the limit
At limit    alert and stop real-model spending
  Dec 09 14:02:11  50% reached: $25.01 of $50.00
  Dec 21 10:40:57  80% reached: $40.03 of $50.00
```

Every member can read the budget. `set` and `remove` need a tenant administrator. `set` keeps the current alerts and limit behavior unless you give new ones: `--alert PERCENT` (repeat it, up to four), `--no-alerts`, `--stop` or `--notify`. `--json` prints the API's answer. A run refused because a stopping budget is used up exits with 3 and says when the budget resets. [Set a monthly budget](budgets.md)
