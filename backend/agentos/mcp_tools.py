"""Tools imported from a workspace's MCP servers: their stored definition and argument checks.

A server's tools/list gives each tool a JSON Schema. Discovery keeps a tool importable only when its
schema describes an object, is at most 32 KiB, uses local references only and is valid JSON Schema.
An imported tool validates every call's arguments against that schema before approval or dispatch,
and the model is offered the same schema.
"""
import base64
import copy
import re
from typing import Literal

from jsonschema import exceptions as schema_errors
from jsonschema.validators import validator_for
from pydantic import ConfigDict, Field, model_validator

from .contracts import InputModel
from .http_tools import Auth, parse_template
from .providers import compact

SERVER_NAME = r"^[a-z][a-z0-9]{1,15}$"
REMOTE_NAME = re.compile(r"^[A-Za-z0-9_.\-/]{1,128}$")
REGISTRY_NAME = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
HEADER_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
MAX_SCHEMA_BYTES = 32768
MAX_DESCRIPTION = 1000
# JavaScript's safe integer range, which header-mirrored integers must stay within.
SAFE_INTEGER = 2**53 - 1


def endpoint(url: str) -> str:
    """An MCP endpoint is an https URL on port 443 with no placeholders. Returns its host."""
    template = parse_template(url)
    if template.placeholders:
        raise ValueError("An MCP endpoint URL takes no {placeholders}")
    return template.host


def header_params(schema) -> list[tuple[tuple[str, ...], str]]:
    """The schema's x-mcp-header annotations as (property path, header name).

    An annotation must sit on a string, integer or boolean property reached from the root only
    through "properties". Anything else makes the tool definition invalid.
    """
    found = []

    def walk(node, path, reachable):
        if isinstance(node, dict):
            if "x-mcp-header" in node:
                name = node["x-mcp-header"]
                if not reachable or not path:
                    raise ValueError("x-mcp-header must annotate a property reached only through properties")
                if not isinstance(name, str) or not HEADER_TOKEN.match(name):
                    raise ValueError("x-mcp-header must be an HTTP field name")
                if node.get("type") not in ("string", "integer", "boolean"):
                    raise ValueError("x-mcp-header applies only to string, integer and boolean properties")
                found.append((tuple(path), name))
            for key, value in node.items():
                if key == "properties" and isinstance(value, dict):
                    for prop, sub in value.items():
                        walk(sub, [*path, prop], reachable)
                elif key != "x-mcp-header":
                    walk(value, path, False)
        elif isinstance(node, list):
            for item in node:
                walk(item, path, False)

    walk(schema, [], True)
    names = [header.lower() for _, header in found]
    if len(set(names)) != len(names):
        raise ValueError("x-mcp-header names must be unique")
    return found


def local_references_only(node):
    if isinstance(node, dict):
        ref = node.get("$ref")
        if ref is not None and not (isinstance(ref, str) and ref.startswith("#")):
            raise ValueError("Only local $ref references are supported")
        for value in node.values():
            local_references_only(value)
    elif isinstance(node, list):
        for item in node:
            local_references_only(item)


def check_schema(schema) -> dict:
    """Raise ValueError with a reason a person can act on when a tool's input schema is unusable."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("The input schema must describe a JSON object")
    try:
        size = len(compact(schema).encode())
    except (TypeError, ValueError):
        raise ValueError("The input schema is not plain JSON") from None
    if size > MAX_SCHEMA_BYTES:
        raise ValueError("The input schema is larger than 32 KiB")
    local_references_only(schema)
    try:
        validator_for(schema).check_schema(schema)
    except schema_errors.SchemaError:
        raise ValueError("The input schema is not valid JSON Schema") from None
    header_params(schema)
    return schema


def schema_model(name: str, schema: dict) -> type[InputModel]:
    """An argument model that accepts exactly what the tool's JSON Schema accepts."""
    frozen = copy.deepcopy(schema)
    validator = validator_for(frozen)(frozen)

    class McpArguments(InputModel):
        model_config = ConfigDict(extra="allow", allow_inf_nan=False)

        @model_validator(mode="before")
        @classmethod
        def conforms(cls, value):
            if not isinstance(value, dict):
                raise ValueError("Arguments must be a JSON object")
            try:
                error = next(validator.iter_errors(value), None)
            except Exception:  # A schema the validator cannot evaluate rejects the call.
                raise ValueError("The arguments could not be checked against the tool's schema") from None
            if error is not None:
                raise ValueError("The arguments do not match the tool's input schema")
            return value

        @classmethod
        def model_json_schema(cls, *args, **kwargs):
            return copy.deepcopy(frozen)

    McpArguments.__name__ = McpArguments.__qualname__ = name
    return McpArguments


def registry_name(server: str, tool: str) -> str:
    """The name the model calls: the server name, an underscore and the tool name, lowercased."""
    part = re.sub(r"[^a-z0-9]+", "_", tool.lower()).strip("_")
    name = f"{server}_{part}"[:64].rstrip("_")
    if not REGISTRY_NAME.match(name):
        raise ValueError(f"{tool} cannot be given a valid tool name")
    return name


def header_value(value: str) -> str:
    """A value as an HTTP header: as is when it is plain printable ASCII, otherwise Base64 in the MCP sentinel."""
    plain = (value == value.strip() and all(0x20 <= ord(c) <= 0x7E for c in value)
             and not (value.startswith("=?base64?") and value.endswith("?=")))
    if plain and value:
        return value
    return "=?base64?" + base64.b64encode(value.encode()).decode() + "?="


def catalog_entry(raw) -> dict:
    """One discovered tool as stored for review, with the reason it cannot be imported, if any."""
    entry = {"name": None, "title": None, "description": "", "input_schema": None,
             "read_only_hint": False, "destructive_hint": True, "problem": None}
    if not isinstance(raw, dict):
        return {**entry, "problem": "The server described this tool in an unexpected shape"}
    name = raw.get("name")
    annotations = raw.get("annotations") if isinstance(raw.get("annotations"), dict) else {}
    title = raw.get("title") if isinstance(raw.get("title"), str) else annotations.get("title")
    description = raw.get("description") if isinstance(raw.get("description"), str) else ""
    entry.update(name=name if isinstance(name, str) else None,
                 title=title[:200] if isinstance(title, str) else None,
                 description=description[:MAX_DESCRIPTION],
                 read_only_hint=annotations.get("readOnlyHint") is True,
                 destructive_hint=annotations.get("destructiveHint") is not False)
    if not isinstance(name, str) or not REMOTE_NAME.match(name):
        return {**entry, "problem": "The tool name uses characters AgentOS does not support"}
    try:
        entry["input_schema"] = check_schema(raw.get("inputSchema"))
    except ValueError as exc:
        entry["problem"] = str(exc)
    return entry


class McpToolSpec(InputModel):
    """Where an imported tool lives and how to call it. Pinned in the tool version."""
    server: str = Field(pattern=SERVER_NAME)
    url: str = Field(min_length=9, max_length=2048)
    tool: str = Field(min_length=1, max_length=128)
    auth: Auth | None = None
    # The protocol era discovery found, tried first at dispatch. Either era still works.
    era: Literal["modern", "legacy"] | None = None
    # The administrator's statement that calls only read: they need no approval and may be retried.
    read_only: bool = False

    @model_validator(mode="after")
    def consistent(self):
        endpoint(self.url)
        if not REMOTE_NAME.match(self.tool):
            raise ValueError("The MCP tool name uses unsupported characters")
        return self

    @property
    def host(self) -> str:
        return endpoint(self.url)

    def dump(self) -> dict:
        data = {"server": self.server, "url": self.url, "tool": self.tool, "era": self.era,
                "read_only": self.read_only}
        if self.auth is not None:
            data["auth"] = self.auth.model_dump()
        return data
