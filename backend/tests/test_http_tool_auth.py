"""HTTP tool definitions that name a workspace secret: validation, request placement and stored shape."""
import pytest
from pydantic import ValidationError

from agentos.http_tools import HttpToolInput
from agentos.tool_catalog import from_definition, http_tool

FORECAST = {"name": "forecast", "description": "Paid weather forecast.",
            "url": "https://api.example.com/v1/forecast?units=metric",
            "parameters": [{"name": "city"}, {"name": "days", "type": "integer", "required": False}]}


def spec(auth, **changes):
    return HttpToolInput.model_validate({**FORECAST, "auth": auth, **changes})


@pytest.mark.parametrize("auth,reason", [
    ({"type": "bearer", "secret": "weather_key", "name": "Authorization"}, "leave the name empty"),
    ({"type": "header", "secret": "weather_key"}, "need a header or parameter name"),
    ({"type": "query", "secret": "weather_key"}, "need a header or parameter name"),
    ({"type": "header", "secret": "weather_key", "name": "Host"}, "sets the Host header itself"),
    ({"type": "header", "secret": "weather_key", "name": "content-type"}, "sets the content-type header itself"),
    ({"type": "header", "secret": "weather_key", "name": "X Key"}, "pattern"),
    ({"type": "bearer", "secret": "Weather-Key"}, "pattern"),
    ({"type": "query", "secret": "weather_key", "name": "city"}, "same name as another parameter"),
    ({"type": "query", "secret": "weather_key", "name": "units"}, "same name as another parameter"),
    ({"type": "basic", "secret": "weather_key"}, "bearer"),
])
def test_secret_references_are_validated(auth, reason):
    with pytest.raises(ValidationError, match=reason):
        spec(auth)


def test_the_secret_goes_where_the_definition_says_and_only_at_dispatch():
    bearer = spec({"type": "bearer", "secret": "weather_key"}).auth
    assert bearer.headers("abc") == {"Authorization": "Bearer abc"}
    assert spec({"type": "header", "secret": "weather_key", "name": "X-Api-Key"}).auth.headers("abc") == {
        "X-Api-Key": "abc"}
    query = spec({"type": "query", "secret": "weather_key", "name": "appid"})
    assert query.auth.headers("abc") == {}
    assert query.request({"city": "Pune", "days": 2}, "a b&c")[0] == (
        "https://api.example.com/v1/forecast?units=metric&city=Pune&days=2&appid=a%20b%26c")
    # Without the value, as when a call is authorized, the URL carries no secret.
    assert "appid" not in query.request({"city": "Pune", "days": None})[0]
    post = spec({"type": "query", "secret": "weather_key", "name": "appid"}, method="POST")
    assert post.request({"city": "Pune", "days": None}, "k") == (
        "https://api.example.com/v1/forecast?units=metric&appid=k", {"city": "Pune"})


def test_definitions_store_the_secret_name_and_keep_their_earlier_shape_without_one():
    tool = http_tool(spec({"type": "header", "secret": "weather_key", "name": "X-Api-Key"}))
    stored = tool.metadata()
    assert stored["http"]["auth"] == {"type": "header", "secret": "weather_key", "name": "X-Api-Key"}
    again = from_definition("forecast", 2, stored)
    assert again.http.auth == tool.http.auth and again.metadata() == stored
    assert "auth" not in http_tool(HttpToolInput.model_validate(FORECAST)).metadata()["http"]
    # The model sees the tool's inputs, never how it authenticates.
    assert "weather_key" not in str(tool.function())
