"""Imported MCP tools in the catalog and gateway: risk, retries, stored definitions and checks before a call."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agentos.config import tool_hosts
from agentos.model_engine import retryable, writes_once
from agentos.providers import ModelFailure, ToolCall
from agentos.tool_catalog import from_definition, mcp_tool
from agentos.tool_gateway import authorize

from test_mcp_tools import SCHEMA, spec


def test_only_read_only_tools_skip_approval_and_retry():
    reader = mcp_tool("wiki_ask_question", "Ask.", SCHEMA, spec(read_only=True), approval=False)
    guarded = mcp_tool("wiki_ask_question", "Ask.", SCHEMA, spec(read_only=True), approval=True)
    writer = mcp_tool("wiki_ask_question", "Ask.", SCHEMA, spec(read_only=False), approval=False)
    assert (reader.risk, guarded.risk, writer.risk) == ("low", "high", "high")
    assert retryable(reader) and not writes_once(reader)
    assert writes_once(writer) and not retryable(writer)
    assert reader.metadata()["idempotency"] == "read_only" and writer.metadata()["idempotency"] == "at_most_once"


def test_a_stored_definition_resolves_to_the_same_tool_and_schema():
    tool = mcp_tool("wiki_ask_question", "Ask about a repository.", SCHEMA,
                    spec(read_only=True, era="legacy", auth={"type": "bearer", "secret": "wiki_key"}), False, 45, 4096)
    stored = tool.metadata()
    assert stored["implementation"] == "mcp_v1" and stored["input_schema"] == SCHEMA
    assert stored["mcp"] == {"server": "wiki", "url": "https://mcp.example.com/mcp", "tool": "ask_question",
                             "era": "legacy", "read_only": True, "auth": {"type": "bearer", "secret": "wiki_key",
                                                                          "name": None}}
    again = from_definition("wiki_ask_question", 3, stored)
    assert again.metadata() == stored and (again.timeout, again.output_bytes) == (45, 4096)
    assert again.function()["function"]["parameters"] == SCHEMA
    assert again.inputs.model_validate({"repo": "a/b", "limit": 2}).model_dump() == {"repo": "a/b", "limit": 2}
    for broken in ({**stored, "timeout_seconds": 61}, {**stored, "input_schema": {"type": "array"}},
                   {**stored, "mcp": {**stored["mcp"], "url": "http://mcp.example.com/mcp"}},
                   {**stored, "risk": "medium"}):
        assert from_definition("wiki_ask_question", 3, broken) is None


@pytest.fixture
def hosts(monkeypatch):
    def allow(value):
        monkeypatch.setenv("AGENTOS_TOOL_HOSTS", value)
        tool_hosts.cache_clear()
    yield allow
    tool_hosts.cache_clear()


@pytest.mark.parametrize("allowed,arguments,code", [
    ("mcp.example.com", {"repo": 5}, "invalid_tool_arguments"),
    ("mcp.example.com", {"repo": "a", "extra": True}, "invalid_tool_arguments"),
    ("other.example.com", {"repo": "a"}, "tool_destination_denied"),
])
def test_bad_calls_are_refused_before_approval(hosts, allowed, arguments, code):
    hosts(allowed)
    tool = mcp_tool("wiki_ask_question", "Ask.", SCHEMA, spec(), approval=True)
    action = ToolCall(call_id="c1", name="wiki_ask_question", arguments=arguments)
    db = SimpleNamespace(execute=AsyncMock())
    with pytest.raises(ModelFailure, match=code):
        asyncio.run(authorize(db, None, {"request": action.model_dump()}, tool, action))
    db.execute.assert_not_awaited()
