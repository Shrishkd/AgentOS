"""The current_time and wikipedia_summary built-in tools."""
import asyncio
import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest
from pydantic import ValidationError

from agentos import tool_egress
from agentos.providers import ModelFailure
from agentos.tool_catalog import Clock
from agentos.tool_gateway import current_time


def test_current_time_defaults_to_utc():
    now = datetime(2026, 11, 30, 9, 30, tzinfo=UTC)
    assert current_time(Clock(), now) == {"utc": "2026-11-30T09:30:00+00:00", "local": "2026-11-30T09:30:00+00:00",
                                          "timezone": "UTC", "weekday": "Monday"}
    with pytest.raises(ModelFailure, match="unknown_timezone"):
        current_time(Clock(timezone="Not/AZone"), now)
    with pytest.raises(ValidationError):
        Clock(timezone="../etc/passwd x")


def test_current_time_converts_to_a_named_zone():
    try:
        ZoneInfo("Asia/Kolkata")
    except ZoneInfoNotFoundError:
        pytest.skip("This host has no IANA time zone database. The container image ships one.")
    now = datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
    result = current_time(Clock(timezone="Asia/Kolkata"), now)
    assert result["local"] == "2026-12-01T01:30:00+05:30" and result["weekday"] == "Tuesday"


@pytest.mark.parametrize("body,expected", [
    ({"query": {"pages": [{"title": "Durability", "extract": " Durable text. "}]}},
     {"title": "Durability", "found": True, "summary": "Durable text.", "truncated": False}),
    ({"query": {"pages": [{"title": "Nope", "missing": True}]}}, {"title": "Nope", "found": False}),
])
def test_wikipedia_summary_reads_one_page(monkeypatch, body, expected):
    async def fetch(url, host, limit):
        assert host == "en.wikipedia.org" and url.startswith("https://en.wikipedia.org/w/api.php?")
        return json.dumps(body)
    monkeypatch.setattr(tool_egress, "fetch", fetch)
    title = expected["title"]
    assert asyncio.run(tool_egress.summary(title)) == expected


@pytest.mark.parametrize("body", [{"query": {"pages": []}}, {"query": {"pages": [{"title": 1, "extract": "x"}]}},
                                  {"query": {"pages": [{"title": "t", "extract": None}]}}, {"nope": 1}])
def test_malformed_wikipedia_replies_are_tool_errors(monkeypatch, body):
    async def fetch(url, host, limit):
        return json.dumps(body)
    monkeypatch.setattr(tool_egress, "fetch", fetch)
    with pytest.raises(ModelFailure, match="tool_http_response"):
        asyncio.run(tool_egress.summary("t"))
