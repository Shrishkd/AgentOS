# Set a monthly budget

A workspace budget is a monthly limit, in US dollars, on what the workspace spends on real models. AgentOS alerts as spending passes the thresholds you choose. It can also stop real-model spending once the limit is reached.

## What counts

The budget counts priced model calls made in the current UTC calendar month:

- **Reported calls** count their estimated cost: the tokens the provider reported, at the worker's prices.
- **Calls with an unknown outcome**, such as a provider timeout, count the worst case reserved for them, because the provider may have charged for them. The dashboard shows them as **Unconfirmed calls**.
- **Routing calls**, in which a worker's model chooses the agent for a request in plain language, count like run calls. [Ask in plain language](routing.md)
- **Mock and built-in runs** cost nothing.

Prices come from `AGENTOS_MODEL_INPUT_USD_PER_MILLION` and `AGENTOS_MODEL_OUTPUT_USD_PER_MILLION` on the worker that serves the model. Without them, AgentOS cannot count a call and lists it under **Unpriced calls**. [Configure prices](model-runtime.md)

Each call is counted in the month it started. The month resets at 00:00 UTC on the first day.

## Set a budget

Open **Usage & analytics** and choose **Set a budget**. Only tenant administrators can set, change or remove it, but every member can see spending. Through the API, an administrator sends:

```json
PUT /budget
{"monthly_limit_usd": "50", "alert_thresholds": [50, 80], "enforcement": "notify"}
```

| Field | Rules |
| --- | --- |
| `monthly_limit_usd` | More than 0 and at most 1,000,000, with up to six decimal places. Send it as a string, such as `"12.50"`, to keep it exact. |
| `alert_thresholds` | Up to four percentages of the limit, from 1 to 99. Default `[80]`. The limit itself always alerts. |
| `enforcement` | `notify` only alerts. `block` also stops real-model spending at the limit. Default `notify`. |

From a terminal: `agentos budget set 50 --alert 50 --alert 80 --stop`. [Use the command line](cli.md#budget)

`DELETE /budget` removes the budget. Alerts stop and nothing is refused, but spending stays visible.

## Alerts

Each threshold, and the limit, alerts once a month. Spending is checked when a model call is settled, and the alert is recorded in the same transaction as that call's usage. If you set a budget that spending has already passed, the alerts it has reached are sent at once. Changing the limit arms every alert again for the new limit. Changing only the thresholds or the enforcement sends nothing for thresholds that already alerted.

Alerts appear under **Alerts this month** and go to every webhook subscribed to a budget event:

| Event | Sent when |
| --- | --- |
| `budget.threshold_reached` | Spending reached one of the alert thresholds. |
| `budget.limit_reached` | Spending reached the limit. |

```json
{"type":"budget.threshold_reached","timestamp":"2026-12-14T09:31:07.512Z","data":{"tenant_id":"9dcd5de7-…","budget":{"period":"2026-12","threshold_percent":80,"monthly_limit_usd":"50","spent_usd":"40.0213","enforcement":"notify","resets_at":"2027-01-01T00:00:00Z"}}}
```

`spent_usd` is the spending that reached the threshold. `threshold_percent` is 100 for `budget.limit_reached`. Amounts are decimal strings. Deliveries are signed and retried like every webhook. [Receive webhooks](webhooks.md)

## Stop spending at the limit

With **Alert and stop real-model spending** (`"enforcement": "block"`), AgentOS refuses real-model spending once the limit is reached:

- **New runs** of a version that uses a real model are refused with 429 `budget_exhausted`. `Retry-After` gives the seconds until the month resets. Mock and built-in runs are still accepted.
- **Running runs** stop at their next model call. Before each call, a worker reserves the call's worst-case cost: the prompt and the largest answer it may request. If that would pass the limit, the run fails with `workspace_budget_exhausted` and nothing is sent to the provider. A call that fits is given only as many output tokens as the money left allows.
- **Calls in flight** count against the limit as they reserve, and reservations are taken one at a time per workspace, so concurrent runs cannot pass the limit together.
- **Unpriced models** cannot be checked, so their calls fail with `pricing_unavailable` while a stopping budget is set.

While the limit is reached, every page of the dashboard shows a banner. Raise the limit, switch to **Only alert** or remove the budget to resume.

The worst case is an estimate made before the call. A provider's own bill can differ, for example when its tokenizer counts the prompt differently. [How reservations work](model-runtime.md#limits-and-failure-records)

## Read spending

`GET /budget` returns this month's spending, the budget and the alerts it has sent this month. Any member may read it.

| Field | Meaning |
| --- | --- |
| `budget` | `monthly_limit_usd`, `alert_thresholds`, `enforcement` and who last changed it, or `null`. |
| `period_start`, `period_end` | The UTC month: its first moment and the first moment of the next. |
| `spent_usd` | Reported cost plus `unconfirmed_usd`. This is what the limit is compared with. |
| `unconfirmed_usd` | The reserved worst case of calls whose outcome is unknown. |
| `in_flight_usd` | Reserved by calls running now. Only a stopping budget counts it, before each call. |
| `unpriced_calls` | Reported calls to a model without prices. |
| `remaining_usd` | The limit minus `spent_usd`, never below 0, or `null` without a budget. |
| `exhausted`, `blocking` | The limit is reached, and the budget refuses real-model runs. |
| `days` | Spending per UTC day of the month, for the chart. |
| `alerts` | This month's alerts, newest first. |

## API

All routes use the tenant prefix.

| Route | Who | Purpose |
| --- | --- | --- |
| `GET /budget` | Any member | Spending, the budget and this month's alerts. |
| `PUT /budget` | Tenant administrator | Set or replace the budget. 200 with the same body as `GET`. Records `budget.updated` in the audit log. |
| `DELETE /budget` | Tenant administrator | Remove the budget. 204, or 404 when none is set. Records `budget.removed`. |
