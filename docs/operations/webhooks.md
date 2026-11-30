# Receive webhooks when runs finish

A webhook tells another system that a run has finished or is waiting for a reviewer, or that spending has reached a budget alert, as soon as it happens, so the system does not need to keep checking. AgentOS sends a signed `POST` to an HTTPS endpoint you choose. Signatures follow the [Standard Webhooks](https://www.standardwebhooks.com/) specification, so its libraries for many languages can verify them.

## Allow the receiver's host

The operator decides where webhooks may go, in two lists of exact DNS names. Set both on the API and the worker:

| Setting | Receivers | Rules |
| --- | --- | --- |
| `AGENTOS_WEBHOOK_HOSTS` | Public services, such as `hooks.example.com` | `https://` on port 443. Every address the name resolves to must be public. |
| `AGENTOS_WEBHOOK_LOCAL_HOSTS` | Receivers on your own network, such as `hooks.internal.example.org` | `http://` or `https://` on any port. Private addresses are allowed. Loopback, link-local (including cloud metadata at `169.254.169.254`), multicast and reserved addresses are refused. |

HTTPS certificates are checked against the public certificate authorities that workers trust, so an `https://` receiver on your own network needs a certificate they accept.

The local Compose stack allows `host.docker.internal` as a local host, so `agentos listen` can receive webhooks on your machine. The production overlay allows no local hosts unless you set them.

## Add a webhook

Open **Webhooks** and choose **Add webhook**. Through the API, a tenant administrator sends:

```json
POST /webhooks
{"url": "https://hooks.example.com/agentos", "events": ["run.succeeded", "run.failed"], "description": "CI notifier"}
```

| Field | Rules |
| --- | --- |
| `url` | On an allowed host, without credentials or a fragment. |
| `events` | One or more of the events below. |
| `description` | Optional, up to 200 characters. |
| `include_output` | Optional, default `false`. Adds the run's output to `run.succeeded` events. Output can hold anything an agent produced, and output over 16 KiB is left out and marked with `output_omitted: true`. |

The response includes the signing secret, such as `whsec_kS0Y…`, **once**. Copy it to the receiver. AgentOS seals it so that only workers can open it, and no endpoint returns it again. A workspace can have 20 webhooks. Only tenant administrators can see or change them, because a URL may itself hold a credential.

## Events

| Event | Sent when |
| --- | --- |
| `run.succeeded` | A run finished with an answer. |
| `run.failed` | A run failed. `failure_reason` holds the code, such as `tool_timeout` or `approval_rejected`. |
| `run.cancelled` | A run was cancelled. |
| `run.timed_out` | A run passed its deadline. |
| `run.waiting_for_approval` | A tool call needs a reviewer. `approvals` lists what to review. |
| `budget.threshold_reached` | This month's spending reached one of the budget's alert thresholds. [Set a monthly budget](budgets.md) |
| `budget.limit_reached` | This month's spending reached the budget's limit. |
| `webhook.test` | You chose **Send test event**, or called `POST /webhooks/{id}/test`. It is sent even while the webhook is paused. |

A delivery is queued in the same database transaction as the run's state change, or as the usage that reached a budget alert. An event is never lost, and a change that rolled back is never reported.

## What arrives

```http
POST /agentos HTTP/1.1
Content-Type: application/json
User-Agent: AgentOS/0.1 (webhooks)
webhook-id: 7b8f5664-3c55-4a0e-9e57-1f6b9f8d2a10
webhook-timestamp: 1796034169
webhook-signature: v1,K5oZfzN95Z9UVu1EsfQmfVNQhnkZ2pj9o9NDN/H/pI4=

{"type":"run.succeeded","timestamp":"2026-11-30T17:12:49.212311Z","data":{"tenant_id":"9dcd5de7-…","run":{"id":"196f6a57-…","status":"SUCCEEDED","agent_id":"400cdcdb-…","agent_name":"Demo assistant (openai/gpt-oss-120b)","agent_version_id":"9a7e…","created_at":"2026-11-30T17:12:47.880145Z","failure_reason":null,"output":{"answer":"The product of 23 × 19 is 437."}}}}
```

- `webhook-id` is the same on every attempt of one delivery. Use it to ignore a repeat.
- `webhook-timestamp` is the attempt time in Unix seconds.
- `timestamp` in the body is when the run changed state.

A `run.waiting_for_approval` event adds the calls to review:

```json
"approvals": [{"id": "68ddf567-…", "tool_name": "save_report", "risk": "high", "expires_at": "2026-11-30T17:21:51Z"}]
```

A budget event describes the month instead of a run. Its amounts are decimal strings:

```json
{"type":"budget.limit_reached","timestamp":"2026-12-28T16:02:44.108Z","data":{"tenant_id":"9dcd5de7-…","budget":{"period":"2026-12","threshold_percent":100,"monthly_limit_usd":"50","spent_usd":"50.0071","enforcement":"block","resets_at":"2027-01-01T00:00:00Z"}}}
```

## Verify a delivery

Compute an HMAC-SHA256 over `{webhook-id}.{webhook-timestamp}.{raw body}`, keyed by the base64-decoded part of the secret after `whsec_`. Compare its base64 form, in constant time, with each `v1,` signature in the header; any one may match. Refuse timestamps more than five minutes from now, so a captured delivery cannot be replayed. Verify the raw bytes: parsing and re-serializing the JSON changes them.

```python
import base64, hashlib, hmac, time

def verified(secret: str, headers, body: bytes) -> bool:
    message, stamp = headers["webhook-id"], headers["webhook-timestamp"]
    if abs(time.time() - int(stamp)) > 300:
        return False
    key = base64.b64decode(secret.removeprefix("whsec_"))
    expected = base64.b64encode(hmac.new(key, f"{message}.{stamp}.".encode() + body, hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(s.removeprefix("v1,"), expected)
               for s in headers["webhook-signature"].split() if s.startswith("v1,"))
```

In Node.js, Python, Go, Ruby, PHP, Java and other languages, the `standardwebhooks` packages do the same:

```js
import { Webhook } from "standardwebhooks";
const payload = new Webhook(secret).verify(rawBody, headers); // throws when the signature does not match
```

Answer with any 2xx status within 15 seconds, then do the work. A slow receiver times out and gets the delivery again.

## Retries and the delivery log

An attempt succeeds with a 2xx answer. Anything else fails, including redirects, which are not followed. After a failed attempt AgentOS tries again after about 5 seconds, 5 minutes, 30 minutes, 2, 5, 10, 14 and 20 hours, and 24 hours: ten attempts over about three days. Each delay varies by up to 10%, and a later `Retry-After` from the receiver is honored up to 24 hours.

- **At least once.** A worker that stops mid-attempt leaves the delivery to another worker, so a receiver can see a delivery twice. Deduplicate by `webhook-id`.
- **No ordering.** Deliveries can arrive out of order. Use `timestamp`, or the run's state from the API, when order matters.
- **410 Gone stops a webhook.** The webhook shows **Stopped by receiver** until an administrator resumes it.
- **Paused webhooks.** A paused webhook queues nothing. A delivery that was already queued fails with `webhook_disabled`.

Open **Deliveries** on a webhook to see each delivery: its event and run, the result and HTTP status, the number of attempts and the time of the next one. **Body** shows the exact signed body. **Send again** repeats a finished delivery with the same `webhook-id` and body. Finished deliveries are kept for 30 days.

| Failure | Meaning |
| --- | --- |
| `webhook_http_status` | The receiver answered with a status other than 2xx. The status is recorded. |
| `webhook_timeout` | No answer within 15 seconds. |
| `webhook_unavailable` | The connection failed, for example because nothing was listening. |
| `webhook_destination_denied` | The host is no longer allowed, or resolved to an address AgentOS may not contact. |
| `receiver_gone` | The receiver answered 410 Gone. Deliveries stopped. |
| `webhook_secret_unavailable` | The worker could not open the signing secret, for example after the workspace key pair changed. Rotate the secret. |
| `webhook_disabled` | The webhook was paused when the delivery was due. |

## Rotate the secret

**Rotate secret** issues a new secret and shows it once. For the next 24 hours each delivery carries two signatures, one for each secret, so the receiver can switch without missing events. If the old secret leaked, tick **Stop signing with the current secret now**, or send `{"keep_previous": false}` to `POST /webhooks/{id}/rotate-secret`. Rotating again ends the earlier secret's grace period at once.

When the operator replaces the workspace secret key pair, existing signing secrets can no longer be opened. Those webhooks show **Needs a new secret** until you rotate their secrets.

## Try it on your machine

With the local stack running:

```powershell
pip install ./cli
agentos login --tenant <tenant-id>
agentos listen
```

`agentos listen` adds a temporary webhook for every event that delivers to `http://host.docker.internal:8787/`. It verifies each delivery like a real receiver and prints one line per event. When you stop it with Ctrl+C, it removes the webhook. [Use the command line](cli.md)

## API

All routes use the tenant prefix and need a tenant administrator, except `GET /webhooks/hosts`, which any member may read.

| Route | Purpose |
| --- | --- |
| `GET /webhooks/hosts` | The allowed public and local hosts, and the event names. |
| `GET /webhooks`, `GET /webhooks/{id}` | Webhooks with their secret status, pending count and last delivery. |
| `POST /webhooks` | Add a webhook. 201 with `secret`. |
| `PATCH /webhooks/{id}` | Change `url`, `description`, `events`, `include_output` or `enabled`. |
| `DELETE /webhooks/{id}` | Remove a webhook with its secrets and delivery history. |
| `POST /webhooks/{id}/rotate-secret` | New secret, returned once. Optional `{"keep_previous": false}`. |
| `POST /webhooks/{id}/test` | Queue a `webhook.test` delivery. 202. |
| `GET /webhooks/{id}/deliveries?status=` | Deliveries, newest first. |
| `GET /webhooks/{id}/deliveries/{delivery_id}` | One delivery, with the signed `body`. |
| `POST /webhooks/{id}/deliveries/{delivery_id}/retry` | Send a finished delivery again. 409 `delivery_pending` while it is still being sent. |
