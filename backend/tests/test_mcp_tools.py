"""MCP tool definitions: discovered schemas, header annotations, naming and the pinned spec."""
import pytest

from agentos.mcp_tools import McpToolSpec, catalog_entry, check_schema, header_params, registry_name

SCHEMA = {"type": "object", "properties": {"repo": {"type": "string"}, "limit": {"type": "integer", "minimum": 1}},
          "required": ["repo"], "additionalProperties": False}


def spec(**changes):
    return McpToolSpec.model_validate({"server": "wiki", "url": "https://mcp.example.com/mcp", "tool": "ask_question",
                                       **changes})


@pytest.mark.parametrize("schema,reason", [
    ({"type": "array"}, "must describe a JSON object"),
    (None, "must describe a JSON object"),
    ({"type": "object", "properties": {"a": {"$ref": "https://example.com/s.json"}}}, "Only local"),
    ({"type": "object", "properties": {"a": {"type": 5}}}, "not valid JSON Schema"),
    ({"type": "object", "properties": {"a": {"type": "string", "description": "x" * 40000}}}, "larger than 32 KiB"),
    ({"type": "object", "properties": {"a": {"type": "array", "items": {"type": "string", "x-mcp-header": "A"}}}},
     "reached only through properties"),
    ({"type": "object", "properties": {"a": {"type": "number", "x-mcp-header": "A"}}}, "string, integer and boolean"),
    ({"type": "object", "properties": {"a": {"type": "string", "x-mcp-header": "Bad Name"}}}, "HTTP field name"),
    ({"type": "object", "properties": {"a": {"type": "string", "x-mcp-header": "Same"},
                                       "b": {"type": "string", "x-mcp-header": "same"}}}, "unique"),
])
def test_unusable_schemas_are_explained(schema, reason):
    with pytest.raises(ValueError, match=reason):
        check_schema(schema)
    assert reason in catalog_entry({"name": "tool", "inputSchema": schema})["problem"]


def test_header_annotations_are_found_through_nested_properties():
    schema = {"type": "object", "properties": {"where": {"type": "object", "properties": {
        "region": {"type": "string", "x-mcp-header": "Region"}}}}}
    assert check_schema(schema) is schema and header_params(schema) == [(("where", "region"), "Region")]


def test_discovered_tools_keep_hints_and_bounded_descriptions():
    entry = catalog_entry({"name": "ask_question", "title": "Ask", "description": "d" * 5000, "inputSchema": SCHEMA,
                           "annotations": {"readOnlyHint": True, "destructiveHint": False}})
    assert (entry["title"], len(entry["description"]), entry["read_only_hint"], entry["destructive_hint"],
            entry["problem"]) == ("Ask", 1000, True, False, None)
    assert catalog_entry({"name": "has space", "inputSchema": SCHEMA})["problem"].startswith("The tool name")
    assert catalog_entry("not a tool")["problem"]


@pytest.mark.parametrize("server,tool,name", [("wiki", "ask_question", "wiki_ask_question"),
                                              ("gh", "Repos.List-Issues", "gh_repos_list_issues"),
                                              ("wiki", "x" * 100, "wiki_" + "x" * 59)])
def test_registry_names_are_safe_function_names(server, tool, name):
    assert registry_name(server, tool) == name
