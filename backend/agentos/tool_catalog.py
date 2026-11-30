"""Tools a version can run: code-deployed tools from the catalog, and HTTP tools a workspace defines."""
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, ValidationError
from sqlalchemy import text

from .contracts import InputModel
from .http_tools import HttpToolInput
from .mcp_tools import McpToolSpec, check_schema, schema_model
from .providers import TEXT_TOOL, TOOL_DEFINITION, TextArgs


class Calculation(InputModel):
    expression: str = Field(min_length=1, max_length=128)


class Search(InputModel):
    query: str = Field(min_length=1, max_length=160)


class GetPage(InputModel):
    url: str = Field(min_length=1, max_length=2048)


class Clock(InputModel):
    timezone: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_+\-/]+$")


class Article(InputModel):
    title: str = Field(min_length=1, max_length=256)


class Inventory(InputModel):
    category: Literal["hardware", "software"]
    limit: int = Field(default=10, ge=1, le=20, strict=True)


class Report(InputModel):
    title: str = Field(min_length=1, max_length=160)
    sections: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(min_length=1, max_length=12)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    inputs: type[InputModel]
    risk: str = "low"
    timeout: int = 2
    output_bytes: int = 16384
    http: HttpToolInput | None = None
    mcp: McpToolSpec | None = None

    def metadata(self):
        if self.http is not None:
            implementation = "http_v1"
            idempotency = "read_only" if self.http.method == "GET" else "at_most_once"
        elif self.mcp is not None:
            implementation = "mcp_v1"
            idempotency = "read_only" if self.mcp.read_only else "at_most_once"
        else:
            implementation = self.name + "_v1"
            idempotency = "step_key" if self.name == "save_report" else "read_only"
        data = {"description": self.description, "input_schema": self.inputs.model_json_schema(),
                "implementation": implementation, "risk": self.risk, "timeout_seconds": self.timeout,
                "max_output_bytes": self.output_bytes, "permission": self.name + ":execute",
                "idempotency": idempotency}
        if self.http is not None:
            data["http"] = {"method": self.http.method, "url": self.http.url,
                            "parameters": [p.model_dump() for p in self.http.parameters]}
            if self.http.auth is not None:
                # Only the secret's name is stored. Definitions without a secret keep their earlier shape.
                data["http"]["auth"] = self.http.auth.model_dump()
        if self.mcp is not None:
            data["mcp"] = self.mcp.dump()
        return data

    def matches(self, definition):
        return definition == self.metadata() or (self.name == "text_length" and definition == TOOL_DEFINITION)

    def function(self):
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                  "parameters": self.inputs.model_json_schema()}}


CATALOG = {tool.name: tool for tool in (
    Tool("text_length", TEXT_TOOL["function"]["description"], TextArgs),
    Tool("calculator", "Evaluate a bounded arithmetic expression with +, -, *, / and parentheses.", Calculation),
    Tool("inventory_lookup", "List items by category in the read-only sample inventory.", Inventory),
    Tool("current_time", "Return the current date, time and weekday, optionally in an IANA time zone such as "
         "Asia/Kolkata or America/New_York.", Clock),
    Tool("web_search", "Search English Wikipedia for matching page titles.", Search, "high", 8),
    Tool("http_get", "Read a text resource from www.rfc-editor.org over HTTPS.", GetPage, "high", 8, 65536),
    Tool("wikipedia_summary", "Read the introduction of an English Wikipedia article by its exact title.",
         Article, "high", 8),
    Tool("save_report", "Save a structured report to the tenant workspace.", Report, "high"),
)}


def http_tool(spec: HttpToolInput) -> Tool:
    return Tool(spec.name, spec.description, spec.arguments(), spec.risk, spec.timeout_seconds,
                spec.max_output_bytes, spec)


def mcp_tool(name: str, description: str, schema: dict, spec: McpToolSpec, approval: bool,
             timeout: int = 30, output_bytes: int = 32768) -> Tool:
    """A tool imported from an MCP server. Calls that may change something always need approval."""
    risk = "high" if approval or not spec.read_only else "low"
    return Tool(name, description, schema_model(name, schema), risk, timeout, output_bytes, mcp=spec)


def from_definition(name: str, version: int, definition) -> Tool | None:
    """The tool a registry row describes, or None when it cannot run."""
    if name in CATALOG:
        tool = CATALOG[name]
        return tool if version == 1 and tool.matches(definition) else None
    if isinstance(definition, dict) and definition.get("implementation") == "mcp_v1":
        try:
            spec = McpToolSpec.model_validate(definition["mcp"])
            timeout, output = definition["timeout_seconds"], definition["max_output_bytes"]
            if (definition["risk"] not in ("low", "high") or not isinstance(definition["description"], str)
                    or type(timeout) is not int or not 1 <= timeout <= 60
                    or type(output) is not int or not 256 <= output <= 65536):
                return None
            return mcp_tool(name, definition["description"], check_schema(definition["input_schema"]), spec,
                            definition["risk"] == "high", timeout, output)
        except (KeyError, TypeError, ValueError, ValidationError):
            return None
    if not isinstance(definition, dict) or definition.get("implementation") != "http_v1":
        return None
    try:
        spec = HttpToolInput.model_validate({
            **definition["http"], "name": name, "description": definition["description"],
            "requires_approval": definition["risk"] == "high", "timeout_seconds": definition["timeout_seconds"],
            "max_output_bytes": definition["max_output_bytes"]})
    except (KeyError, TypeError, ValidationError):
        return None
    return http_tool(spec)


@dataclass(frozen=True)
class Grant:
    id: UUID
    tool: Tool


async def granted(db, claim, name=None) -> dict[str, Grant]:
    query = """SELECT t.id,t.name,t.version,t.definition FROM tool_registry t JOIN version_tools g
        ON g.tenant_id=t.tenant_id AND g.tool_version_id=t.id WHERE t.tenant_id=:tenant AND
        g.agent_version_id=:version AND t.enabled"""
    if name is not None:
        query += " AND t.name=:name FOR SHARE OF t"
    rows = (await db.execute(text(query), {"tenant": claim.tenant, "version": claim.spec.version, "name": name})).mappings()
    grants, seen = {}, set()
    for r in rows:
        if r["name"] in seen:
            # Two granted versions of one name are ambiguous, so neither runs.
            grants.pop(r["name"], None)
            continue
        seen.add(r["name"])
        tool = from_definition(r["name"], r["version"], r["definition"])
        if tool is not None:
            grants[r["name"]] = Grant(r["id"], tool)
    return grants
