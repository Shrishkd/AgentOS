"""Registry rows resolve to runnable tools: built-in catalog versions and workspace HTTP definitions."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from agentos.tool_catalog import CATALOG, from_definition, granted, http_tool

from test_http_tools import ITEM, spec


def test_registered_metadata_records_risk_and_delivery():
    assert http_tool(spec()).risk == "low"
    assert http_tool(spec(requires_approval=True)).risk == "high"
    post = http_tool(spec(ITEM, method="POST")).metadata()
    assert post["risk"] == "high" and post["idempotency"] == "at_most_once" and post["implementation"] == "http_v1"
    assert http_tool(spec()).metadata()["idempotency"] == "read_only"


def test_a_stored_definition_resolves_to_the_same_tool():
    tool = http_tool(spec(ITEM, method="POST", timeout_seconds=7, max_output_bytes=2048))
    again = from_definition("item_lookup", 3, tool.metadata())
    assert again.metadata() == tool.metadata() and again.timeout == 7 and again.output_bytes == 2048
    assert again.function()["function"]["name"] == "item_lookup"


@pytest.mark.parametrize("definition", [{}, None, {"implementation": "http_v1"},
                                        {**http_tool(spec()).metadata(), "http": {"url": "http://x.example.com"}}])
def test_unusable_definitions_do_not_resolve(definition):
    assert from_definition("weather_now", 1, definition) is None


def test_catalog_names_resolve_only_to_their_deployed_version():
    calculator = CATALOG["calculator"]
    assert from_definition("calculator", 1, calculator.metadata()) is calculator
    assert from_definition("calculator", 2, calculator.metadata()) is None
    assert from_definition("calculator", 1, http_tool(spec(name="calculator")).metadata()) is None


def test_two_granted_versions_of_one_name_are_ambiguous():
    weather = http_tool(spec()).metadata()
    rows = [{"id": uuid4(), "name": "weather_now", "version": 1, "definition": weather},
            {"id": uuid4(), "name": "weather_now", "version": 2, "definition": weather},
            {"id": uuid4(), "name": "calculator", "version": 1, "definition": CATALOG["calculator"].metadata()}]
    db = SimpleNamespace(execute=AsyncMock(return_value=Mock(mappings=Mock(return_value=rows))))
    claim = SimpleNamespace(tenant=uuid4(), spec=SimpleNamespace(version=uuid4()))
    grants = asyncio.run(granted(db, claim))
    assert list(grants) == ["calculator"] and grants["calculator"].id == rows[2]["id"]
