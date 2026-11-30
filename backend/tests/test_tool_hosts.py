"""The operator allow-list for workspace HTTP tools, read from AGENTOS_TOOL_HOSTS."""
import pytest
from pydantic import ValidationError

from agentos.config import ToolSettings, tool_hosts


@pytest.fixture
def hosts(monkeypatch):
    def configure(value):
        monkeypatch.setenv("AGENTOS_TOOL_HOSTS", value)
        tool_hosts.cache_clear()
        return tool_hosts()
    yield configure
    monkeypatch.delenv("AGENTOS_TOOL_HOSTS", raising=False)
    tool_hosts.cache_clear()


def test_allowed_hosts_are_exact_dns_names(hosts):
    assert hosts(" api.open-meteo.com, ,api.example.com ") == {"api.open-meteo.com", "api.example.com"}
    assert hosts("") == frozenset()
    for value in ("10.0.0.1", "API.example.com", "localhost", "*.example.com", "https://api.example.com"):
        with pytest.raises(ValidationError):
            ToolSettings(tool_hosts=value)
