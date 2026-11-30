# Connect an MCP server

A Model Context Protocol (MCP) server offers tools that any MCP client can call. AgentOS connects to remote MCP servers over Streamable HTTP. A tenant administrator connects a server, a worker lists its tools, and the administrator chooses which tools agents may use. Each chosen tool becomes an ordinary tool version: you grant it to agent versions, the model decides when to call it, and calls go through the same approval and egress rules as HTTP tools.

## Before you start

The server's host must be on the deployment's allow-list. The local Compose stack allows `mcp.deepwiki.com`, a public server that answers questions about GitHub repositories and needs no key. [Allow the host](http-tools.md#allow-the-host)

A server that needs a key gets it from a workspace secret, sent as a bearer token, a header or a query parameter. [Send an API key](http-tools.md#send-an-api-key)

## Connect and discover

Open **Tools**, then **MCP servers**, and choose **Connect MCP server**. Through the API, a tenant administrator sends:

```json
POST /mcp-servers
{"name": "deepwiki", "url": "https://mcp.deepwiki.com/mcp"}
```

| Field | Rules |
| --- | --- |
| `name` | 2 to 16 lowercase letters or digits, starting with a letter. The names of its tools start with it, as in `deepwiki_ask_wiki_question`. |
| `url` | The server's MCP endpoint: `https://` on port 443 of an allowed host, without credentials, a fragment or placeholders. |
| `auth` | Optional. The same secret settings as HTTP tools. |

A worker discovers the server's tools within a few seconds. The dashboard shows each server as discovering, discovered with its tool count, or failed with the reason. `GET /mcp-servers/{id}` returns the same status, and `POST /mcp-servers/{id}/discover` asks for discovery again after the server changes. Discovery runs in workers, not in the API, because only workers reach the network and open workspace secrets.

For each tool, discovery keeps its name, description, input schema and the server's read-only hint. A tool cannot be added if its input schema:

- does not describe a JSON object;
- is larger than 32 KiB;
- refers to schemas outside itself;
- is not valid JSON Schema.

The reason is shown next to the tool.

## Add tools

Choose the tools to add and say, for each, whether it only reads:

```json
POST /mcp-servers/{id}/tools
{"tools": [{"name": "ask_wiki_question", "read_only": true, "timeout_seconds": 60}]}
```

| Choice | Effect |
| --- | --- |
| `read_only: true` | The tool may run without approval, and a call is retried once if the server is unreachable or busy. Add `requires_approval: true` to have a reviewer approve each call anyway. |
| `read_only: false` (default) | A reviewer approves every call, and AgentOS sends each call at most once. If a worker stops mid-call, the run fails with `tool_outcome_unknown` instead of calling again. |
| `timeout_seconds` | 1 to 60, default 30. |

The server's own read-only hint only sets the default in the dashboard. Whether a tool only reads is the administrator's decision.

Each added tool is pinned as an immutable version with:

- the server's URL and authentication;
- the remote tool name;
- the input schema;
- your choices.

Adding the same tool again unchanged keeps its version. After the server changes a tool's schema, discover again and add it again to create the next version, then grant that version in a new agent version. Disconnecting a server does not break tools already added.

## How a call runs

- **Arguments are checked first.** Before approval or sending, the worker validates the model's arguments against the tool's input schema. A mismatch fails the step with `invalid_tool_arguments`. The model is offered the same schema.
- **The protocol era is detected.** Servers implementing protocol `2026-07-28` get stateless requests with the `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers, and the protocol version in `_meta`. Servers implementing `2025-03-26` to `2025-11-25` get the `initialize` handshake and their session ID. AgentOS tries the era that discovery found and falls back as the specification describes. Arguments that a schema marks with `x-mcp-header` are mirrored into `Mcp-Param-*` headers.
- **Results are shaped for the model.** The model receives `{"is_error": false, "text": "...", "structured": {...}}`. The text items and embedded text resources are joined. Images and other binary content are listed under `omitted` and not stored. A result with `isError` is returned to the model so it can react. A JSON-RPC error fails the step with `mcp_call_rejected`.
- **Egress is bounded.** Hosts must be on the allow-list and resolve only to public addresses, and TLS is verified against the host name. Redirects are not followed, and replies are bounded by the output limit. A reply that echoes the workspace secret has it replaced with `[secret]`.

| Failure | Meaning |
| --- | --- |
| `mcp_unauthorized` | The server answered 401 or 403. Check the secret and how it is sent. |
| `mcp_version_unsupported` | The server supports no protocol version AgentOS speaks. |
| `mcp_protocol_error` | The reply did not follow the protocol. |
| `mcp_list_failed` | The server returned an error when asked for its tools. |
| `mcp_call_rejected` | The server rejected the call, for example because the tool was removed. |

## Try it

With the local stack running, `python scripts/demo.py` connects DeepWiki and adds `read_wiki_structure` and `ask_wiki_question` as read-only tools. When a worker serves a real model, the demo also creates a repository guide agent and asks it *"What is the fastapi/fastapi repository, and what are its main parts?"*

The mock model answers with the whole tool result, and a wiki page is usually longer than the output cap, so try MCP tools with a real model. [Connect a model](model-runtime.md)

`python scripts/check_foundation.py` checks the whole flow without leaving your machine:

- connection checks;
- worker discovery, including refusal of a private address;
- adding tools as versions;
- schema checks;
- approval for tools that may change something;
- discovering again and disconnecting.

With `--browser` it also connects a server and adds a tool in the dashboard.
