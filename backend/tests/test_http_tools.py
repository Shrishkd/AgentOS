"""Workspace HTTP tool definitions: URL templates, typed parameters, argument models and requests."""
import pytest
from pydantic import ValidationError

from agentos.http_tools import HttpToolInput
from agentos.providers import ModelFailure

WEATHER = {"name": "weather_now", "description": "Current weather at a location.",
           "url": "https://api.open-meteo.com/v1/forecast?current=temperature_2m",
           "parameters": [{"name": "latitude", "type": "number", "minimum": -90, "maximum": 90},
                          {"name": "longitude", "type": "number", "minimum": -180, "maximum": 180},
                          {"name": "units", "choices": ["celsius", "fahrenheit"], "required": False}]}
ITEM = {"name": "item_lookup", "description": "Look up one item.", "url": "https://api.example.com/v1/items/{item}",
        "parameters": [{"name": "item"}, {"name": "verbose", "type": "boolean", "required": False}]}


def spec(base=WEATHER, **changes):
    return HttpToolInput.model_validate({**base, **changes})


@pytest.mark.parametrize("url,reason", [
    ("http://api.example.com/v1", "https://"),
    ("https://api.example.com:8443/v1", "port 443"),
    ("https://user:secret@api.example.com/v1", "without credentials"),
    ("https://10.0.0.8/v1", "DNS host"),
    ("https://localhost/v1", "DNS host"),
    ("https://api.example.com/v1#part", "fragment"),
    ("https://api.example.com/a b", "without spaces"),
    ("https://{item}.example.com/v1", "DNS host"),
    ("https://api.example.com/v1?q={item}", "only in the URL path"),
    ("https://api.example.com/v1/{item}/{item}", "only once"),
    ("https://api.example.com/v1/{city}", "not a declared parameter"),
])
def test_templates_keep_arguments_out_of_the_origin(url, reason):
    with pytest.raises(ValidationError, match=reason):
        spec(ITEM, url=url)


@pytest.mark.parametrize("parameters,reason", [
    ([{"name": "item"}, {"name": "item"}], "unique"),
    ([{"name": "item", "required": False}], "required string or integer"),
    ([{"name": "item", "type": "boolean"}], "required string or integer"),
    ([{"name": "item"}, {"name": "json"}], "reserved"),
    ([{"name": "item"}, {"name": "model_name"}], "reserved"),
    ([{"name": "item", "type": "integer", "choices": ["a"]}], "Only string"),
    ([{"name": "item", "minimum": 1}], "Only integer and number"),
    ([{"name": "item", "type": "integer", "minimum": 5, "maximum": 1}], "must not exceed"),
    ([{"name": "Item"}], "pattern"),
])
def test_parameters_are_validated(parameters, reason):
    with pytest.raises(ValidationError, match=reason):
        spec(ITEM, parameters=parameters)


def test_get_query_names_cannot_collide_with_the_template_query():
    with pytest.raises(ValidationError, match="same name"):
        spec(WEATHER, url="https://api.open-meteo.com/v1/forecast?latitude=1")
    assert spec(WEATHER, url="https://api.open-meteo.com/v1/forecast?latitude=1", method="POST")


def test_arguments_are_typed_bounded_and_strict():
    model = spec().arguments()
    assert model.model_validate({"latitude": 35, "longitude": 139.7}).model_dump() == {
        "latitude": 35.0, "longitude": 139.7, "units": None}
    # Models often send null for an unused optional argument.
    assert model.model_validate({"latitude": 1, "longitude": 2, "units": None}).units is None
    for bad in ({"latitude": True, "longitude": 1}, {"latitude": "35", "longitude": 1}, {"latitude": 91, "longitude": 1},
                {"latitude": 1, "longitude": 1, "units": "kelvin"}, {"latitude": 1}, {"latitude": 1, "longitude": 1, "x": 1}):
        with pytest.raises(ValidationError):
            model.model_validate(bad)
    schema = model.model_json_schema()
    assert schema["required"] == ["latitude", "longitude"]
    assert schema["properties"]["units"] == {"default": None, "enum": ["celsius", "fahrenheit"], "title": "Units",
                                             "type": "string"}


def test_get_requests_encode_path_values_and_append_sorted_query_arguments():
    item = spec(ITEM)
    url, body = item.request({"item": "a/b c?", "verbose": True})
    assert url == "https://api.example.com/v1/items/a%2Fb%20c%3F?verbose=true" and body is None
    url, _ = spec().request({"latitude": 35.0, "longitude": 139.7, "units": None})
    assert url == "https://api.open-meteo.com/v1/forecast?current=temperature_2m&latitude=35.0&longitude=139.7"
    for value in (".", ".."):
        with pytest.raises(ModelFailure, match="invalid_tool_arguments"):
            item.request({"item": value})


def test_post_requests_send_the_other_arguments_as_json():
    url, body = spec(ITEM, method="POST").request({"item": "42", "verbose": False})
    assert url == "https://api.example.com/v1/items/42" and body == {"verbose": False}


def test_get_approval_is_optional_and_post_always_needs_it():
    assert spec().risk == "low"
    assert spec(requires_approval=True).risk == "high"
    assert spec(ITEM, method="POST").risk == "high"
    assert spec().host == "api.open-meteo.com"
