# Ask in plain language

Starting a run usually means choosing an agent version and writing its input. With routing you describe what you need instead, and AgentOS chooses the agent. Type "What's the weather in Tokyo right now?" on the dashboard's **Ask** page, and the router hands it to the published agent with a weather tool. That agent's ordinary run answers, and the answer appears on the same page. The run keeps its usual timeline, so you can still see which agent was chosen, why, and every model and tool step it took.

Choosing a version and starting a run yourself works as before. Routing is an extra way in.

## What the router chooses from

The router considers an agent when all of these hold:

- Routing is on for the agent. It is on for new agents. Turn it off on the agent's page, under **Routing**, to keep an agent out of the router's choices while still running it yourself.
- The agent has a published version, and the newest published version uses a real model (the `openai-compatible` provider). Mock and built-in versions take structured input such as `{"tool_call": ...}`, not requests in words, so the router never chooses them.
- A healthy worker serves that version's model.

The **Ask** page lists the agents the router can choose and, for every other agent, why not. `GET /routes/candidates` returns the same list.

The router reads each candidate's name, description, the newest published version's instructions (the first 300 characters) and the names and descriptions of its granted tools. A description that says what the agent is for, such as "Current weather conditions for any city.", is the most useful thing you can add. Edit it on the agent's page under **Routing**. A version stays unchanged, so editing the description never affects runs already started.

## How a request is routed

1. `POST /routes` records the request as pending. The API answers 202 at once.
2. A worker claims the request. Workers decide, because only they hold the model's API key.
3. The worker asks its model to choose. The model sees the request and the candidates, and calls a `choose_agent` tool with an agent's exact name and a one-sentence reason. It may answer that none fits, and then no run starts. The route records the model, the reason and the call's token usage.
4. The worker starts an ordinary run of the chosen agent's newest published version, with `{"request": "<your words>"}` as its input. The run, its first events and the route's decision commit together. The run's submission key is `route:<route id>`, so one request never starts two runs.
5. The chosen agent works as usual: it calls its granted tools, waits for approval when a protected tool needs it, and returns its answer.

When there are more than 20 candidates, words shortlist the 20 likeliest before the model is asked.

**When the model cannot choose.** If the worker has no model, the model call fails (for example Groq answers 429 when its free tier is busy), the reply names no valid agent, or a stopping budget has no room for the call, the router matches words instead. It scores each candidate by the words it shares with the request, with everyday relatives (rain and forecast count as weather, an arithmetic expression as calculator). The route's `method` is then `keywords`, its `reason` says why the model did not decide, and the considered agents carry their scores. A request that matches no agent's words is `unmatched`.

## Outcomes

| Status | Meaning |
| --- | --- |
| `pending` | Waiting for a worker. A request that no worker routes within 10 minutes fails with `expired` instead of starting late. |
| `routed` | An agent was chosen and its run started. Follow `run_id`. |
| `unmatched` | No agent fits. The reason says why. Describe your agents better or start a run yourself. |
| `failed` | An agent may fit, but no run started: `no_agents` (none was available when the worker looked), `budget_exhausted`, `quota_exceeded` (the pending run limit), `version_unavailable` (the chosen version was deactivated meanwhile), `expired` or `routing_attempts_exhausted` (workers stopped while routing it three times). |

A worker that stops in the middle of a routing call leaves the request to another worker after the claim expires. That worker does not ask the model again: it records the first call's outcome as unknown, counting its reserved worst case toward the budget, and matches words.

## Cost and limits

A routing call is small: with gpt-oss-120b on Groq it used about 650 input and 120 output tokens to choose among four agents. It counts toward the [workspace budget](budgets.md) like any model call, while it is in flight and once reported, and its tokens and estimated cost are kept on the route. The per-model charts under **Usage & analytics** count run calls only.

A request counts as one submission toward the workspace's submissions per minute. When a budget that stops spending is used up, `POST /routes` answers 429 `budget_exhausted`, because every agent the router can choose uses a real model.

## API

All routes are relative to `/v1/tenants/{tenant_id}`. Developers and administrators ask. Every member can read.

| Method and path | Request | Answer |
| --- | --- | --- |
| `POST /routes` | `{"prompt": "...", "priority": 0}` (prompt 1 to 8000 characters) and an `Idempotency-Key` header | 202 with the pending route. A repeated key with the same request returns the first route with 200; a different request returns 409. 422 `no_routable_agents` when no agent could ever be chosen. |
| `GET /routes` | Optional `status`, `limit` and `cursor` | The workspace's requests, newest first. |
| `GET /routes/{id}` | | One request: `status`, `method`, `agent_name`, `agent_version_number`, `run_id`, `run_status`, `reason`, `failure`, `candidates`, and the routing call's `model`, `usage_status`, tokens and `estimated_cost`. |
| `GET /routes/candidates` | | Every agent with its newest published version, `eligible`, and `problem` when it is not: `routing_off`, `no_published_version`, `structured_input` or `model_unserved`. |
| `PATCH /agents/{id}` | `{"description": "...", "routable": false}`, either or both | The updated agent. |

Runs that the router started carry `route_id`, and the run page links back to the request.

## From the command line

```sh
agentos ask "What's the weather in Tokyo right now?"
agentos ask is it raining in Paris --json
```

`agentos ask` waits for the router, prints which agent it chose and why on standard error, follows the run, and prints the answer. It exits 1 when no agent fits or the run fails, and accepts `--no-wait`, `--timeout`, `--priority` and `--key` like `agentos run`. `agentos agents` shows whether routing is on for each agent. [Use the command line](cli.md)

## Try it

With a real model configured (see the [model guide](model-runtime.md)), `python scripts/demo.py` publishes a demo assistant with a calculator, a character counter, world clocks and a weather tool, and a repository guide with DeepWiki tools, then asks the router one question. Open **Ask** and try:

- "What's the weather in Tokyo right now?"
- "What is 15% of 80?"
- "How is the pallets/flask repository organized?"
- "Book me a flight to Lisbon." No demo agent books flights, so this one is unmatched.

Publish a second, narrower agent, such as a weather desk with only `weather_now` and the description "Current weather conditions for any city.", and the router starts sending weather questions there.
