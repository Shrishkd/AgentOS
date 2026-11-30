"""A client for remote MCP servers over Streamable HTTP, for both protocol eras.

Modern servers (protocol 2026-07-28) are stateless: every request carries its protocol version,
client identity and capabilities in params._meta, plus the MCP-Protocol-Version, Mcp-Method and
Mcp-Name headers. Servers implementing 2025-03-26 to 2025-11-25 need an initialize handshake first
and may assign a session ID. Following the specification's compatibility rules, the client sends a
modern request and falls back to the handshake when the server rejects it with 400, 404 or 405 and
no recognized modern JSON-RPC error. A server's reply may be JSON or an SSE stream.

All traffic uses the egress rules of HTTP tools: an allowed host, a validated public address,
TLS verified against the name, no redirects and bounded replies.
"""
import itertools
import json
import re
from dataclasses import dataclass
from urllib.parse import quote, urlencode

import httpx

from . import tool_egress
from .mcp_tools import SAFE_INTEGER, catalog_entry, header_params, header_value
from .providers import ModelFailure, compact

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
CLIENT = {"name": "AgentOS", "version": "0.1"}
META = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientInfo": CLIENT,
        "io.modelcontextprotocol/clientCapabilities": {}}
UNSUPPORTED_VERSION = -32022
MAX_TOOLS, MAX_PAGES = 200, 10
DISCOVERY_BYTES = 1_048_576
SESSION_ID = re.compile(r"^[\x21-\x7e]{1,256}$")
FALLBACK = (400, 404, 405)


def answer(status):
    """Rejections are read, so the client can tell a modern refusal from a legacy server."""
    if status in (401, 403):
        raise ModelFailure("mcp_unauthorized")
    if status in (429, 502, 503, 504):
        raise ModelFailure("tool_http_busy")
    if status not in (200, 202, *FALLBACK):
        raise ModelFailure("tool_http_response")


def events(text: str, complete_only=False):
    """The data payloads of an SSE body, one per event."""
    blocks = re.split(r"\r?\n\r?\n", text)
    if complete_only:
        blocks = blocks[:-1]
    for block in blocks:
        data = [line[5:].removeprefix(" ") for line in block.splitlines() if line.startswith("data:")]
        if data:
            yield "\n".join(data)


def messages(reply: tool_egress.Exchange) -> list:
    if reply.media == "text/event-stream":
        # Events other than the reply, such as progress or a partial event after it, are skipped.
        found = []
        for data in events(reply.text):
            try:
                found.append(json.loads(data, parse_constant=tool_egress.reject_constant))
            except (ValueError, RecursionError):
                continue
        return found
    if reply.media == "application/json":
        try:
            parsed = json.loads(reply.text, parse_constant=tool_egress.reject_constant)
            return parsed if isinstance(parsed, list) else [parsed]
        except (ValueError, RecursionError):
            pass
    raise ModelFailure("mcp_protocol_error")


def rpc_error(reply: tool_egress.Exchange) -> dict | None:
    """The JSON-RPC error a rejection carries, if its body is one."""
    try:
        body = json.loads(reply.text) if reply.text.strip() else None
    except (ValueError, RecursionError):
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) and isinstance(error.get("code"), int) else None


def modern_error(status: int, error: dict | None) -> bool:
    """Modern servers reject with codes reserved for MCP (-32099 to -32020), or 404 and -32601."""
    if error is None:
        return False
    return -32099 <= error["code"] <= -32020 or (status == 404 and error["code"] == -32601)


def at_path(arguments: dict, path: tuple[str, ...]):
    value = arguments
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def param_headers(schema: dict, arguments: dict) -> dict[str, str]:
    """Mirror the arguments that the tool's schema marks with x-mcp-header into Mcp-Param headers."""
    headers = {}
    for path, name in header_params(schema):
        value = at_path(arguments, path)
        if value is None:
            continue
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, int):
            if abs(value) > SAFE_INTEGER:
                raise ModelFailure("invalid_tool_arguments")
            text = str(value)
        elif isinstance(value, str):
            text = value
        else:
            raise ModelFailure("invalid_tool_arguments")
        headers["Mcp-Param-" + name] = header_value(text)
    return headers


@dataclass
class Client:
    connection: tool_egress.Connection
    url: str
    headers: dict
    limit: int
    era: str | None = None
    credential: str | None = None
    version: str | None = None
    session: str | None = None
    server: dict | None = None

    def __post_init__(self):
        self.ids = itertools.count(1)

    async def post(self, body: dict, headers: dict, request_id=None) -> tool_egress.Exchange:
        def done(data: bytearray) -> bool:
            # A server may leave its SSE stream open after the reply; stop once the reply is here.
            if request_id is None:
                return False
            text = data.decode("utf-8", "ignore")
            for payload in events(text, complete_only=True):
                try:
                    message = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("id") == request_id and (
                        "result" in message or "error" in message):
                    return True
            return False

        sent = {**self.headers, "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                **headers}
        reply = await self.connection.send("POST", self.url, self.limit, answer, compact(body).encode(), sent, done)
        if self.credential:
            reply = reply._replace(text=reply.text.replace(self.credential, tool_egress.REDACTED))
        return reply

    def result(self, reply: tool_egress.Exchange, request_id, failure: str) -> dict:
        for message in messages(reply):
            if isinstance(message, dict) and message.get("id") == request_id:
                if "error" in message:
                    raise ModelFailure(failure)
                if isinstance(message.get("result"), dict):
                    return message["result"]
        raise ModelFailure("mcp_protocol_error")

    async def request(self, method: str, params: dict, failure: str, extra: dict | None = None) -> dict:
        if self.era != "legacy":
            request_id = next(self.ids)
            headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method, **(extra or {})}
            if method == "tools/call":
                headers["Mcp-Name"] = header_value(params["name"])
            reply = await self.post({"jsonrpc": "2.0", "id": request_id, "method": method,
                                     "params": {**params, "_meta": META}}, headers, request_id)
            if reply.status == 200:
                self.era = "modern"
                result = self.result(reply, request_id, failure)
                meta = result.get("_meta") if isinstance(result.get("_meta"), dict) else {}
                info = meta.get("io.modelcontextprotocol/serverInfo")
                self.server = info if isinstance(info, dict) else self.server
                return result
            error = rpc_error(reply)
            if reply.status not in FALLBACK or modern_error(reply.status, error):
                if error is not None and error["code"] == UNSUPPORTED_VERSION:
                    raise ModelFailure("mcp_version_unsupported")
                raise ModelFailure(failure if error is not None else "mcp_protocol_error")
            if self.era == "modern":
                raise ModelFailure("mcp_protocol_error")
            self.era = "legacy"
        if self.version is None:
            await self.initialize()
        request_id = next(self.ids)
        reply = await self.post({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
                                self.legacy_headers(), request_id)
        if reply.status != 200:
            raise ModelFailure(failure if rpc_error(reply) is not None else "mcp_protocol_error")
        return self.result(reply, request_id, failure)

    def legacy_headers(self) -> dict:
        headers = {}
        if self.version != "2025-03-26":
            headers["MCP-Protocol-Version"] = self.version
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        return headers

    async def initialize(self):
        request_id = next(self.ids)
        reply = await self.post({"jsonrpc": "2.0", "id": request_id, "method": "initialize", "params": {
            "protocolVersion": LEGACY[0], "capabilities": {}, "clientInfo": CLIENT}}, {}, request_id)
        if reply.status != 200:
            raise ModelFailure("mcp_protocol_error")
        result = self.result(reply, request_id, "mcp_protocol_error")
        if result.get("protocolVersion") not in LEGACY:
            raise ModelFailure("mcp_version_unsupported")
        self.version = result["protocolVersion"]
        session = reply.headers.get("mcp-session-id")
        if session is not None and not SESSION_ID.match(session):
            raise ModelFailure("mcp_protocol_error")
        self.session = session
        self.server = result.get("serverInfo") if isinstance(result.get("serverInfo"), dict) else None
        notice = await self.post({"jsonrpc": "2.0", "method": "notifications/initialized"}, self.legacy_headers())
        if notice.status not in (200, 202):
            raise ModelFailure("mcp_protocol_error")


def target(url: str, auth, credential: str | None) -> tuple[str, dict]:
    """The endpoint URL and headers that carry a workspace secret, as the auth settings say."""
    if auth is None or credential is None:
        return url, {}
    if auth.type == "query":
        return url + ("&" if "?" in url else "?") + urlencode({auth.name: credential}, quote_via=quote), {}
    return url, auth.headers(credential)


def session_timeout(seconds: float) -> httpx.Timeout:
    # A tool may think for a while before it answers, so reads wait as long as the call may last.
    return httpx.Timeout(5, read=seconds)


async def discover(url: str, host: str, auth=None, credential: str | None = None, era: str | None = None) -> dict:
    """List a server's tools for review: protocol era and version, server identity and catalog entries."""
    tool_egress.allowed(host)
    address, headers = target(url, auth, credential)
    async with tool_egress.pinned(host, session_timeout(30)) as connection:
        async with tool_egress.network_failures():
            client = Client(connection, address, headers, DISCOVERY_BYTES, era, credential)
            tools, cursor = [], None
            for _ in range(MAX_PAGES):
                result = await client.request("tools/list", {"cursor": cursor} if cursor else {}, "mcp_list_failed")
                page = result.get("tools")
                if not isinstance(page, list):
                    raise ModelFailure("mcp_protocol_error")
                tools.extend(page)
                cursor = result.get("nextCursor")
                if not isinstance(cursor, str) or not cursor or len(tools) >= MAX_TOOLS:
                    break
    entries = [catalog_entry(tool if _plain(tool) else None) for tool in tools[:MAX_TOOLS]]
    server = client.server if client.server and _plain(client.server) else None
    return {"era": client.era, "protocol_version": client.version or MODERN, "server_info": server,
            "tools": entries}


def _plain(value) -> bool:
    try:
        tool_egress.storable(value)
        compact(value)
        return True
    except (ValueError, TypeError, UnicodeError):
        return False


def shape(result: dict) -> dict:
    """A tool result for the model: its text, structured content and error flag. Other content is named, not kept."""
    content = result.get("content", [])
    if not isinstance(content, list) or ("content" not in result and "structuredContent" not in result):
        raise ModelFailure("mcp_protocol_error")
    texts, omitted = [], set()
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            texts.append(item["text"])
        elif (isinstance(item, dict) and item.get("type") == "resource" and isinstance(item.get("resource"), dict)
              and isinstance(item["resource"].get("text"), str)):
            texts.append(item["resource"]["text"])
        else:
            omitted.add(str(item.get("type")) if isinstance(item, dict) else "unknown")
    shaped = {"is_error": result.get("isError") is True, "text": "\n\n".join(texts)}
    if "structuredContent" in result:
        shaped["structured"] = result["structuredContent"]
    if omitted:
        shaped["omitted"] = sorted(omitted)
    try:
        return tool_egress.storable(shaped)
    except (ValueError, UnicodeError):
        raise ModelFailure("mcp_protocol_error") from None


async def call_tool(spec, schema: dict, arguments: dict, limit: int, timeout: float, credential: str | None = None):
    """Call one imported tool. A tool-level error (isError) is a result the model can read."""
    tool_egress.allowed(spec.host)
    extra = param_headers(schema, arguments)
    address, headers = target(spec.url, spec.auth, credential)
    async with tool_egress.pinned(spec.host, session_timeout(timeout)) as connection:
        async with tool_egress.network_failures():
            client = Client(connection, address, headers, limit, spec.era, credential)
            result = await client.request("tools/call", {"name": spec.tool, "arguments": arguments},
                                          "mcp_call_rejected", extra)
    return shape(result)
