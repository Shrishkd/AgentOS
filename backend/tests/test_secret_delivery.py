"""Workspace secrets at dispatch: opened only by the worker, sent as defined, kept out of replies."""
import asyncio
import json
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agentos import tool_egress, vault
from agentos.config import tool_hosts
from agentos.http_tools import HttpToolInput
from agentos.providers import ModelFailure
from agentos.tool_catalog import CATALOG, http_tool
from agentos.tool_gateway import credential

ITEM = {"name": "item_lookup", "description": "Look up one item.", "url": "https://api.example.com/v1/items/{item}",
        "parameters": [{"name": "item"}]}
SECRET = "sk-test-0123456789"


@pytest.fixture(autouse=True)
def allowed(monkeypatch):
    monkeypatch.setenv("AGENTOS_TOOL_HOSTS", "api.example.com")
    tool_hosts.cache_clear()
    yield
    tool_hosts.cache_clear()


def tool(auth):
    return http_tool(HttpToolInput.model_validate({**ITEM, "auth": auth}))


@pytest.fixture
def keys(tmp_path):
    private, public = tmp_path / "secrets.key", tmp_path / "secrets.pub"
    vault.generate(private, public, owner=None)
    return private, vault.public_key(public.read_bytes())


def opened(sealed, key_file, tenant, name="item_key"):
    db = SimpleNamespace(scalar=AsyncMock(return_value=sealed))
    claim = SimpleNamespace(tenant=tenant)
    return asyncio.run(credential(db, claim, tool({"type": "bearer", "secret": name}), key_file)), db


def test_the_worker_opens_the_named_secret_for_its_tenant(keys):
    private, public = keys
    tenant = uuid4()
    value, db = opened(vault.seal(public, SECRET, vault.context(tenant, "item_key")), private, tenant)
    assert value == SECRET
    assert db.scalar.await_args.args[1] == {"tenant": tenant, "name": "item_key"}


@pytest.mark.parametrize("case,code", [("missing", "tool_secret_missing"), ("other tenant", "tool_secret_unreadable"),
                                       ("no key file", "tool_secret_unreadable"), ("garbage", "tool_secret_unreadable")])
def test_missing_or_unopenable_secrets_fail_the_step(keys, tmp_path, case, code):
    private, public = keys
    tenant = uuid4()
    sealed = {"missing": None, "other tenant": vault.seal(public, SECRET, vault.context(uuid4(), "item_key")),
              "no key file": vault.seal(public, SECRET, vault.context(tenant, "item_key")),
              "garbage": b"\x01" + b"x" * 80}[case]
    with pytest.raises(ModelFailure, match=code):
        opened(sealed, tmp_path / "absent.key" if case == "no key file" else private, tenant)


def test_tools_without_a_secret_never_query_secrets():
    db = SimpleNamespace(scalar=AsyncMock())
    for item in (CATALOG["calculator"], http_tool(HttpToolInput.model_validate(ITEM))):
        assert asyncio.run(credential(db, SimpleNamespace(tenant=uuid4()), item, None)) is None
    db.scalar.assert_not_awaited()


def send(monkeypatch, auth, secret=SECRET, reply=b'{"ok":true}'):
    seen = []
    client_type = httpx.AsyncClient

    def handle(request):
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=httpx.ByteStream(reply))

    target = tool(auth)

    async def run():
        resolve = AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))])
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw))
        return await tool_egress.call(target.http, target.inputs.model_validate({"item": "42"}), 4096, uuid4(), secret)
    return asyncio.run(run()), seen[0]


@pytest.mark.parametrize("auth,where", [
    ({"type": "bearer", "secret": "item_key"}, ("header", "authorization", "Bearer " + SECRET)),
    ({"type": "header", "secret": "item_key", "name": "X-Api-Key"}, ("header", "x-api-key", SECRET)),
    ({"type": "query", "secret": "item_key", "name": "key"}, ("query", "key", SECRET)),
])
def test_the_secret_is_sent_where_the_definition_says(monkeypatch, auth, where):
    result, request = send(monkeypatch, auth)
    kind, name, value = where
    assert result == {"status": 200, "body": {"ok": True}}
    if kind == "header":
        assert request.headers[name] == value and "key=" not in str(request.url)
    else:
        assert request.url.params[name] == value and "authorization" not in request.headers


def test_a_service_that_echoes_the_secret_gets_it_redacted(monkeypatch):
    echo = json.dumps({"received": {"token": SECRET}, "note": "used " + SECRET}).encode()
    result, _ = send(monkeypatch, {"type": "bearer", "secret": "item_key"}, reply=echo)
    assert SECRET not in json.dumps(result)
    assert result["body"] == {"received": {"token": tool_egress.REDACTED}, "note": "used " + tool_egress.REDACTED}
