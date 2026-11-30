"""The MCP client against a scripted server: both protocol eras, SSE, errors, headers and results."""
import asyncio
import json
import socket
from unittest.mock import AsyncMock

import httpx
import pytest

from agentos import mcp_client, tool_egress
from agentos.config import tool_hosts
from agentos.http_tools import Auth
from agentos.mcp_tools import McpToolSpec
from agentos.providers import ModelFailure

URL = "https://mcp.example.com/mcp"
REAL_CLIENT = httpx.AsyncClient
SCHEMA = {"type": "object", "properties": {"repo": {"type": "string", "x-mcp-header": "Repo"},
                                           "deep": {"type": "boolean"}}, "required": ["repo"]}


@pytest.fixture(autouse=True)
def allowed(monkeypatch):
    monkeypatch.setenv("AGENTOS_TOOL_HOSTS", "mcp.example.com")
    tool_hosts.cache_clear()
    yield
    tool_hosts.cache_clear()


def rpc(result=None, error=None, request_id=None):
    message = {"jsonrpc": "2.0", "id": request_id}
    message.update({"error": error} if error else {"result": result})
    return message


def json_reply(message, status=200, **headers):
    return httpx.Response(status, headers={"content-type": "application/json", **headers},
                          stream=httpx.ByteStream(json.dumps(message).encode()))


def sse_reply(*messages, trailer=b""):
    body = b"".join(b"event: message\ndata: " + json.dumps(m).encode() + b"\n\n" for m in messages) + trailer
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(body))


def run(monkeypatch, server, coroutine_factory):
    """Run the client against server(request, body) -> Response, recording every request."""
    seen = []

    def handle(request):
        body = json.loads(request.content) if request.content else None
        seen.append((request, body))
        return server(request, body)

    async def main():
        resolve = AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))])
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handle), **kw))
        return await coroutine_factory()
    return asyncio.run(main()), seen


TOOLS = [{"name": "ask_question", "description": "Ask about a repository.", "inputSchema": SCHEMA,
          "annotations": {"readOnlyHint": True}},
         {"name": "bad", "inputSchema": {"type": "array"}}]


def test_a_modern_server_gets_stateless_requests_with_version_headers(monkeypatch):
    def server(request, body):
        return json_reply(rpc({"tools": TOOLS, "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "wiki"}}},
                              request_id=body["id"]))

    found, seen = run(monkeypatch, server, lambda: mcp_client.discover(URL, "mcp.example.com"))
    (request, body), = seen
    assert request.headers["mcp-protocol-version"] == mcp_client.MODERN == body["params"]["_meta"][
        "io.modelcontextprotocol/protocolVersion"]
    assert request.headers["mcp-method"] == "tools/list" and "mcp-session-id" not in request.headers
    assert "application/json" in request.headers["accept"] and "text/event-stream" in request.headers["accept"]
    assert (found["era"], found["protocol_version"], found["server_info"]) == ("modern", "2026-07-28", {"name": "wiki"})
    good, bad = found["tools"]
    assert (good["name"], good["read_only_hint"], good["problem"], good["input_schema"]) == (
        "ask_question", True, None, SCHEMA)
    assert bad["problem"] == "The input schema must describe a JSON object"


def test_a_legacy_server_gets_the_initialize_handshake_and_its_session(monkeypatch):
    def server(request, body):
        if "_meta" in (body.get("params") or {}):
            return json_reply({"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "No session"}}, 400)
        if body["method"] == "initialize":
            assert body["params"]["protocolVersion"] == "2025-11-25" and "mcp-protocol-version" not in request.headers
            return sse_reply(rpc({"protocolVersion": "2025-06-18", "serverInfo": {"name": "old"}}, request_id=body["id"]))
        assert request.headers["mcp-session-id"] == "session-7"
        assert request.headers["mcp-protocol-version"] == "2025-06-18"
        if body["method"] == "notifications/initialized":
            return httpx.Response(202, stream=httpx.ByteStream(b""))
        return json_reply(rpc({"tools": TOOLS[:1]}, request_id=body["id"]))

    def with_session(handler):
        def wrapped(request, body):
            reply = handler(request, body)
            if body.get("method") == "initialize":
                reply.headers["mcp-session-id"] = "session-7"
            return reply
        return wrapped

    found, seen = run(monkeypatch, with_session(server), lambda: mcp_client.discover(URL, "mcp.example.com"))
    assert [body["method"] for _, body in seen] == ["tools/list", "initialize", "notifications/initialized",
                                                    "tools/list"]
    assert (found["era"], found["protocol_version"], found["server_info"]) == ("legacy", "2025-06-18", {"name": "old"})


def test_a_known_legacy_server_skips_the_modern_attempt(monkeypatch):
    def server(request, body):
        if body["method"] == "initialize":
            return json_reply(rpc({"protocolVersion": "2025-03-26"}, request_id=body["id"]))
        if body["method"] == "notifications/initialized":
            assert "mcp-protocol-version" not in request.headers  # 2025-03-26 predates the header.
            return httpx.Response(202, stream=httpx.ByteStream(b""))
        return json_reply(rpc({"tools": []}, request_id=body["id"]))

    found, seen = run(monkeypatch, server, lambda: mcp_client.discover(URL, "mcp.example.com", era="legacy"))
    assert [body["method"] for _, body in seen] == ["initialize", "notifications/initialized", "tools/list"]
    assert found["tools"] == []


@pytest.mark.parametrize("reply,code", [
    (lambda b: json_reply({"jsonrpc": "2.0", "id": b["id"], "error": {
        "code": -32022, "message": "Unsupported", "data": {"supported": ["2027-01-01"]}}}, 400), "mcp_version_unsupported"),
    (lambda b: json_reply({"jsonrpc": "2.0", "id": b["id"], "error": {"code": -32020, "message": "Mismatch"}}, 400),
     "mcp_list_failed"),
    (lambda b: httpx.Response(401), "mcp_unauthorized"),
    (lambda b: httpx.Response(503), "tool_http_busy"),
    (lambda b: json_reply(rpc(error={"code": -32603, "message": "boom"}, request_id=b["id"])), "mcp_list_failed"),
    (lambda b: httpx.Response(200, headers={"content-type": "text/html"}, stream=httpx.ByteStream(b"<html>")),
     "mcp_protocol_error"),
])
def test_refusals_and_faults_have_clear_codes(monkeypatch, reply, code):
    with pytest.raises(ModelFailure, match=code):
        run(monkeypatch, lambda request, body: reply(body), lambda: mcp_client.discover(URL, "mcp.example.com"))


def test_an_unsupported_legacy_version_is_refused(monkeypatch):
    def server(request, body):
        return json_reply(rpc({"protocolVersion": "2024-11-05"}, request_id=body["id"]))
    with pytest.raises(ModelFailure, match="mcp_version_unsupported"):
        run(monkeypatch, server, lambda: mcp_client.discover(URL, "mcp.example.com", era="legacy"))


def test_tool_lists_are_paged_and_capped(monkeypatch):
    def server(request, body):
        cursor = int(body["params"].get("cursor", 0))
        page = [{"name": f"tool_{cursor + i}", "inputSchema": {"type": "object"}} for i in range(30)]
        return json_reply(rpc({"tools": page, "nextCursor": str(cursor + 30)}, request_id=body["id"]))
    found, seen = run(monkeypatch, server, lambda: mcp_client.discover(URL, "mcp.example.com"))
    assert len(seen) == 7 and len(found["tools"]) == mcp_client.MAX_TOOLS


def spec(**changes):
    return McpToolSpec.model_validate({"server": "wiki", "url": URL, "tool": "ask_question", **changes})


def test_tool_calls_name_the_tool_mirror_marked_arguments_and_shape_results(monkeypatch):
    def server(request, body):
        assert body["params"] == {"name": "ask_question", "arguments": {"repo": "Größe/x", "deep": True},
                                  "_meta": mcp_client.META}
        assert request.headers["mcp-name"] == "ask_question"
        assert request.headers["mcp-param-repo"] == "=?base64?R3LDtsOfZS94?="
        return sse_reply({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}},
                         rpc({"content": [{"type": "text", "text": "Line one"}, {"type": "image", "data": "AAAA"},
                                          {"type": "resource", "resource": {"uri": "x", "text": "Line two"}}],
                              "structuredContent": {"answer": 42}, "isError": False}, request_id=body["id"]),
                         trailer=b"data: {partial")

    result, _ = run(monkeypatch, server, lambda: mcp_client.call_tool(
        spec(), SCHEMA, {"repo": "Größe/x", "deep": True}, 65536, 10))
    assert result == {"is_error": False, "text": "Line one\n\nLine two", "structured": {"answer": 42},
                      "omitted": ["image"]}


def test_tool_errors_reach_the_model_but_protocol_errors_fail_the_call(monkeypatch):
    error = lambda request, body: json_reply(rpc({"content": [{"type": "text", "text": "Repo not found"}],
                                                  "isError": True}, request_id=body["id"]))
    result, _ = run(monkeypatch, error, lambda: mcp_client.call_tool(spec(), SCHEMA, {"repo": "a"}, 4096, 10))
    assert result == {"is_error": True, "text": "Repo not found"}
    rejected = lambda request, body: json_reply(rpc(error={"code": -32602, "message": "bad"}, request_id=body["id"]))
    with pytest.raises(ModelFailure, match="mcp_call_rejected"):
        run(monkeypatch, rejected, lambda: mcp_client.call_tool(spec(), SCHEMA, {"repo": "a"}, 4096, 10))
    shapeless = lambda request, body: json_reply(rpc({"inputRequests": {}}, request_id=body["id"]))
    with pytest.raises(ModelFailure, match="mcp_protocol_error"):
        run(monkeypatch, shapeless, lambda: mcp_client.call_tool(spec(), SCHEMA, {"repo": "a"}, 4096, 10))


@pytest.mark.parametrize("auth,check", [
    ({"type": "bearer", "secret": "wiki_key"}, lambda r: r.headers["authorization"] == "Bearer sk-wiki-123"),
    ({"type": "query", "secret": "wiki_key", "name": "key"}, lambda r: r.url.params["key"] == "sk-wiki-123"),
])
def test_secrets_are_sent_as_configured_and_redacted_from_results(monkeypatch, auth, check):
    def server(request, body):
        assert check(request)
        return json_reply(rpc({"content": [{"type": "text", "text": "Your key sk-wiki-123 works"}]},
                              request_id=body["id"]))
    result, _ = run(monkeypatch, server, lambda: mcp_client.call_tool(
        spec(auth=Auth.model_validate(auth)), SCHEMA, {"repo": "a"}, 4096, 10, "sk-wiki-123"))
    assert result["text"] == "Your key " + tool_egress.REDACTED + " works"


def test_hosts_off_the_allow_list_are_refused_before_connecting(monkeypatch):
    monkeypatch.setenv("AGENTOS_TOOL_HOSTS", "other.example.com")
    tool_hosts.cache_clear()
    with pytest.raises(ModelFailure, match="tool_destination_denied"):
        run(monkeypatch, lambda request, body: pytest.fail("connected"),
            lambda: mcp_client.discover(URL, "mcp.example.com"))
