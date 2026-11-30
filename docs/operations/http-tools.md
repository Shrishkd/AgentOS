# Define an HTTP tool

For a service that already speaks the Model Context Protocol, connect it as an MCP server instead. [Connect an MCP server](mcp-servers.md)

A workspace HTTP tool lets an agent call a web service that AgentOS does not ship. A tenant administrator describes the service once, with a name, a description for the model, a URL and typed inputs. Agent versions then grant it like any built-in tool, and the model decides when to call it.

## Allow the host

The operator decides which hosts any workspace may call. Set `AGENTOS_TOOL_HOSTS` on both the API and the worker to a comma-separated list of DNS names, matched exactly:

```text
AGENTOS_TOOL_HOSTS=api.open-meteo.com,api.example.com
```

The local Compose stack allows `api.open-meteo.com`, a free weather service that needs no key. Set the variable to an empty value to allow no hosts. IP addresses, wildcards and names without a dot are rejected at startup. `GET /tools/http-hosts` and the **Tools** page show the current list.

## Define the tool

Open **Tools** as a tenant administrator and choose **Define HTTP tool**, or call `POST /tools/http`:

```json
{
  "name": "weather_now",
  "description": "Current temperature and wind speed at a latitude and longitude.",
  "method": "GET",
  "url": "https://api.open-meteo.com/v1/forecast?current=temperature_2m,wind_speed_10m",
  "parameters": [
    {"name": "latitude", "type": "number", "minimum": -90, "maximum": 90, "description": "Decimal degrees"},
    {"name": "longitude", "type": "number", "minimum": -180, "maximum": 180, "description": "Decimal degrees"}
  ]
}
```

| Field | Rules |
| --- | --- |
| `name` | 3 to 48 lowercase letters, digits or underscores, starting with a letter. Built-in tool names are reserved. |
| `description` | Up to 500 characters. The model reads it to decide when the tool helps. |
| `method` | `GET` to read or `POST` to send data. |
| `url` | An `https://` URL on an allowed host and port 443, without credentials or a fragment. A fixed query string is allowed. |
| `parameters` | Up to 16 inputs. Each has a `type` of `string`, `integer`, `number` or `boolean`, an optional `description`, and `required` (default `true`). Strings take `max_length` (default 256) and optional `choices`. Numbers take an optional `minimum` and `maximum`. |
| `requires_approval` | Makes a reviewer approve each GET call. Every POST needs approval regardless. |
| `timeout_seconds` | 1 to 10, default 5. |
| `max_output_bytes` | 256 to 65,536, default 16,384. |
| `auth` | Optional. Sends a workspace secret: `{"type": "bearer", "secret": "name"}`, `{"type": "header", "secret": "name", "name": "X-Api-Key"}` or `{"type": "query", "secret": "name", "name": "appid"}`. [Send an API key](#send-an-api-key) |

### How inputs become a request

- **Path inputs.** Write `{name}` in the URL path, as in `https://api.example.com/v1/items/{item}`. A path input must be a required string or integer. Its value is percent-encoded, so `/`, `?` or `#` in a value stay inside the path segment. The values `.` and `..` are refused.
- **GET.** The other inputs are appended to the query string in name order, after any fixed query in the URL.
- **POST.** The other inputs are sent as a JSON object. The request carries an `Idempotency-Key` header with the step ID, for services that deduplicate.
- **Omitted inputs.** An optional input that is omitted, or sent as `null`, is left out of the request.

The result the model sees is `{"status": 200, "body": ...}`. A JSON reply is parsed. Any other reply is returned as text. A 4xx reply, such as 404, is returned to the model as an answer so it can react. HTTP 429, 502, 503 and 504 fail the call with `tool_http_busy`. Redirects, other server errors and malformed JSON fail with `tool_http_response`.

## Versions

Every saved change creates the next version of the name. Saving an unchanged definition returns the existing version. An agent version keeps the tool version it was granted, so a change reaches an agent only after you grant the new tool version in a new agent version. The version form offers the newest enabled version of each tool. A version may grant at most one version of each name.

Disabling a tool version stops every agent version that grants it, at the next call. The dashboard's **Disable** button acts on the newest version. To return to an older version, disable the newer ones and grant the older one.

## Safety rules

- **Allow-list.** The worker checks the allow-list when a call is authorized and again when it is sent. Removing a host from `AGENTOS_TOOL_HOSTS` and restarting the worker stops every tool that uses it, with `tool_destination_denied`.
- **Public addresses only.** The worker resolves the host, refuses the call if any address is private, loopback, link-local, multicast or reserved, connects to a validated address and verifies TLS against the host name. A host that resolves to an internal address fails with `tool_destination_denied`, even if it is on the allow-list.
- **Limits.** Redirects are not followed. Compressed replies are refused. Bodies over the output limit fail with `tool_output_too_large`.
- **Retries.** A GET that times out or cannot reach the service is retried once.
- **POST is sent at most once.** It is never retried. If a worker stops after sending a POST and before saving the reply, the next attempt fails the run with `tool_outcome_unknown` instead of sending it again. Check the service before you run the agent again.
- **Approval.** A reviewer sees the exact arguments in the [approval inbox](tool-approvals.md) before a POST or a protected GET is sent. Calls with an unusable path value, or to a host that is no longer allowed, are refused before anyone is asked.

## Send an API key

A service that needs a key gets it from a workspace secret. A tenant administrator saves the value once, under **Tools**, **Workspace secrets**, or with `PUT /secrets/{name}` and `{"value": "..."}`. The tool definition names the secret and says where to send it:

| `auth.type` | The request carries |
| --- | --- |
| `bearer` | `Authorization: Bearer <value>` |
| `header` | `<name>: <value>`, for example `X-Api-Key`. Headers that AgentOS sets itself, such as `Host` or `Content-Type`, are refused. |
| `query` | `?<name>=<value>`, for example `appid`. The name may not clash with an input or the URL's fixed query. |

```json
"auth": {"type": "query", "secret": "openweather_key", "name": "appid"}
```

A definition can only name a secret that exists, and it stores the name, never the value. Replacing a secret's value takes effect at the next call, with no new tool version. Deleting it makes every tool that uses it fail with `tool_secret_missing`, before anything is sent. The secrets list shows which enabled tools use each secret.

How a value is protected:

- **Write-only for the API.** Values are 1 to 4,096 printable ASCII characters. The API encrypts each value with the workers' public key as it saves it. It never returns a value, and its database role has no privilege on the encrypted column.
- **Opened only by workers.** A worker opens the value with its private key only while it sends the call. The value is never written to steps, checkpoints, approvals, events or logs. The model and reviewers see the tool's inputs, never the secret.
- **Bound to its name.** Each encrypted value is bound to its tenant and secret name. Copying it to another name or tenant makes the call fail with `tool_secret_unreadable`.
- **Redacted from replies.** If a service echoes the value back, the worker replaces it with `[secret]` before the model or the step history sees the reply.

The local Compose stack creates the key pair on first start, in the `secrets-private` (workers) and `secrets-public` (API) volumes. Production deployments provision it with the other credentials. [Production](production.md)

## Try it

With the local stack running and the default allow-list, define `weather_now` from the example above. Grant it to a mock version and submit this input:

```json
{"tool_call": {"name": "weather_now", "arguments": {"latitude": 35.68, "longitude": 139.69}}}
```

The run's step list shows the tool result from Open-Meteo. With a real model, grant the tool and ask *"What is the weather in Tokyo right now?"*. The model chooses the coordinates. `python scripts/demo.py` defines `weather_now` for you when `api.open-meteo.com` is allowed.

`python scripts/check_foundation.py` checks definitions, versions, grants, refusal of a private address, argument checks, POST approval and at-most-once delivery without leaving your machine. It also checks secrets: administrator-only writes, no value in any response, no ciphertext for the API's database role, opening in the worker, binding to tenant and name, and deletion. With `--browser` it also defines and edits a tool and a secret in the dashboard.
