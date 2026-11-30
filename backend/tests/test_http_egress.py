"""Sending workspace HTTP tool calls: pinned public addresses, statuses, bodies and the host allow-list."""
import asyncio
import json
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from agentos import tool_egress
from agentos.config import tool_hosts
from agentos.http_tools import HttpToolInput
from agentos.model_engine import retryable, writes_once
from agentos.providers import ModelFailure, ToolCall
from agentos.tool_catalog import CATALOG, http_tool
from agentos.tool_gateway import authorize

ITEM = {"name": "item_lookup", "description": "Look up one item.", "url": "https://api.example.com/v1/items/{item}",
        "parameters": [{"name": "item"}, {"name": "count", "type": "integer", "required": False}]}


@pytest.fixture(autouse=True)
def allowed(monkeypatch):
    monkeypatch.setenv("AGENTOS_TOOL_HOSTS", "api.example.com")
    tool_hosts.cache_clear()
    yield
    tool_hosts.cache_clear()


def send(monkeypatch, handle, method="GET", arguments=None, ip="93.184.216.34", limit=4096, key=None):
    tool = http_tool(HttpToolInput.model_validate({**ITEM, "method": method}))
    args = tool.inputs.model_validate(arguments or {"item": "a b", "count": 2})
    client_type = httpx.AsyncClient

    async def run():
        resolve = AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 443))])
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw))
        return await tool_egress.call(tool.http, args, limit, key or uuid4())
    return asyncio.run(run())


def answer(status=200, body=b'{"name":"Keyboard"}', kind="application/json", **headers):
    return lambda request: httpx.Response(status, headers={"content-type": kind, **headers},
                                          stream=httpx.ByteStream(body))


def test_get_reaches_the_pinned_address_with_encoded_arguments(monkeypatch):
    seen = []

    def handle(request):
        seen.append(request)
        return answer()(request)

    assert send(monkeypatch, handle) == {"status": 200, "body": {"name": "Keyboard"}}
    request, = seen
    assert request.method == "GET" and request.url.host == "93.184.216.34"
    assert request.url.raw_path == b"/v1/items/a%20b?count=2"
    assert request.headers["host"] == request.extensions["sni_hostname"] == "api.example.com"
    assert request.headers["user-agent"] == tool_egress.WORKSPACE_AGENT
    assert "idempotency-key" not in request.headers and not request.content


def test_post_sends_json_with_the_step_as_idempotency_key(monkeypatch):
    seen, key = [], uuid4()

    def handle(request):
        seen.append(request)
        return answer(201, b"created", "text/plain; charset=utf-8")(request)

    assert send(monkeypatch, handle, "POST", key=key) == {"status": 201, "body": "created"}
    request, = seen
    assert request.method == "POST" and json.loads(request.content) == {"count": 2}
    assert request.headers["content-type"] == "application/json" and request.headers["idempotency-key"] == str(key)


def test_client_errors_are_answers_the_model_can_read(monkeypatch):
    assert send(monkeypatch, answer(404, b'{"error":"no such item"}', "application/problem+json")) == {
        "status": 404, "body": {"error": "no such item"}}


@pytest.mark.parametrize("status,code", [(429, "tool_http_busy"), (503, "tool_http_busy"), (500, "tool_http_response"),
                                         (302, "tool_http_response"), (101, "tool_http_response")])
def test_overload_faults_and_redirects_fail_the_call(monkeypatch, status, code):
    with pytest.raises(ModelFailure, match=code):
        send(monkeypatch, answer(status, location="https://elsewhere.example.com/"))


@pytest.mark.parametrize("body", [b'{"value": NaN}', b'{"text":"\\u0000"}', b'{"text":"\\ud800"}', b"{not json"])
def test_json_that_cannot_be_stored_is_a_bad_response(monkeypatch, body):
    with pytest.raises(ModelFailure, match="tool_http_response"):
        send(monkeypatch, answer(200, body))


def test_bodies_over_the_output_limit_are_refused(monkeypatch):
    with pytest.raises(ModelFailure, match="tool_output_too_large"):
        send(monkeypatch, answer(200, b"x" * 300, "text/plain"), limit=256)


@pytest.mark.parametrize("ip", ["10.1.2.3", "127.0.0.1", "169.254.169.254", "::1"])
def test_hosts_resolving_to_private_addresses_are_denied(monkeypatch, ip):
    with pytest.raises(ModelFailure, match="tool_destination_denied"):
        send(monkeypatch, answer(), ip=ip)


def test_a_host_removed_from_the_allow_list_is_denied_at_dispatch(monkeypatch):
    monkeypatch.setenv("AGENTOS_TOOL_HOSTS", "api.other.example.com")
    tool_hosts.cache_clear()
    with pytest.raises(ModelFailure, match="tool_destination_denied"):
        send(monkeypatch, answer())


@pytest.mark.parametrize("hosts,item,code", [("api.other.example.com", "42", "tool_destination_denied"),
                                             ("api.example.com", "..", "invalid_tool_arguments")])
def test_unusable_calls_are_refused_before_anyone_is_asked_to_approve(monkeypatch, hosts, item, code):
    monkeypatch.setenv("AGENTOS_TOOL_HOSTS", hosts)
    tool_hosts.cache_clear()
    tool = http_tool(HttpToolInput.model_validate({**ITEM, "method": "POST"}))
    action = ToolCall(call_id="c1", name="item_lookup", arguments={"item": item})
    db = SimpleNamespace(execute=AsyncMock())
    with pytest.raises(ModelFailure, match=code):
        asyncio.run(authorize(db, None, {"request": action.model_dump()}, tool, action))
    db.execute.assert_not_awaited()


def test_only_reads_are_retried_and_only_writes_are_sent_once():
    get = http_tool(HttpToolInput.model_validate(ITEM))
    post = http_tool(HttpToolInput.model_validate({**ITEM, "method": "POST"}))
    assert retryable(get) and not writes_once(get)
    assert writes_once(post) and not retryable(post)
    assert retryable(CATALOG["web_search"]) and not retryable(CATALOG["save_report"])
    assert not writes_once(CATALOG["save_report"])
