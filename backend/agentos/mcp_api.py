"""Workspace MCP servers: connect one, let a worker discover its tools, import the ones you want."""
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import Field, model_validator
from sqlalchemy import text

from .access import Access
from .config import tool_hosts
from .contracts import InputModel
from .domain import DomainError
from .http_tools import Auth
from .mcp_tools import SERVER_NAME, McpToolSpec, endpoint, registry_name
from .providers import compact
from .queries import Cursor, Limit, one, page
from .tool_catalog import CATALOG, mcp_tool
from .tools_api import administrator, save_version

router = APIRouter(prefix="/v1/tenants/{tenant_id}", tags=["MCP servers"])
SERVERS = """SELECT t.id,t.name,t.url,t.auth,t.status,t.requested_at,t.synced_at,t.sync_error,t.era,
    t.protocol_version,t.server_info,t.tools,t.created_at,t.updated_at FROM mcp_servers t WHERE t.tenant_id=:tenant"""


class ServerInput(InputModel):
    name: str = Field(pattern=SERVER_NAME)
    url: str = Field(min_length=9, max_length=2048)
    auth: Auth | None = None

    @model_validator(mode="after")
    def valid_endpoint(self):
        endpoint(self.url)
        return self


class ImportChoice(InputModel):
    name: str = Field(min_length=1, max_length=128)
    # The administrator states that calls only read. Anything else needs approval and is sent once.
    read_only: bool = False
    requires_approval: bool = False
    timeout_seconds: int = Field(default=30, ge=1, le=60, strict=True)


class ImportInput(InputModel):
    tools: list[ImportChoice] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique(self):
        names = [choice.name for choice in self.tools]
        if len(set(names)) != len(names):
            raise ValueError("Choose each tool once")
        return self


async def secret_exists(access, auth: Auth | None) -> None:
    if auth is not None and not await access.db.scalar(text("""SELECT EXISTS(SELECT FROM workspace_secrets
            WHERE tenant_id=:tenant AND name=:name)"""), {"tenant": access.tenant, "name": auth.secret}):
        raise DomainError(422, "unknown_secret", f"No workspace secret is named {auth.secret}. Create it first.")


@router.get("/mcp-servers")
async def list_servers(access: Access, limit: Limit = 50, cursor: Cursor = None):
    return await page(access, SERVERS, "mcp_servers", limit, cursor)


@router.get("/mcp-servers/{server_id}")
async def get_server(server_id: UUID, access: Access):
    return await one(access, SERVERS + " AND t.id=:id", id=server_id)


@router.post("/mcp-servers", status_code=201)
async def connect(body: ServerInput, access: Access):
    """Register a server. A worker discovers its tools within a few seconds."""
    administrator(access)
    host = endpoint(body.url)
    if host not in tool_hosts():
        raise DomainError(422, "tool_host_not_allowed", f"{host} is not an allowed tool host. "
                          "The operator lists allowed hosts in AGENTOS_TOOL_HOSTS.")
    await secret_exists(access, body.auth)
    server_id = await access.db.scalar(text("""INSERT INTO mcp_servers(tenant_id,name,url,auth,updated_by)
        VALUES (:tenant,:name,:url,CAST(:auth AS jsonb),:user) ON CONFLICT (tenant_id,name) DO NOTHING RETURNING id"""),
        {"tenant": access.tenant, "name": body.name, "url": body.url, "user": access.user,
         "auth": compact(body.auth.model_dump()) if body.auth else None})
    if server_id is None:
        raise DomainError(409, "mcp_server_name_conflict", "Another MCP server in this workspace has this name.")
    await access.audit("mcp_server.connected", server_id)
    return await get_server(server_id, access)


@router.post("/mcp-servers/{server_id}/discover", status_code=202)
async def discover(server_id: UUID, access: Access):
    """Ask a worker to list the server's tools again, for example after the server changed."""
    administrator(access)
    await one(access, """UPDATE mcp_servers SET status='requested',requested_at=clock_timestamp(),
        updated_at=clock_timestamp(),updated_by=:user WHERE tenant_id=:tenant AND id=:id RETURNING id""",
              id=server_id, user=access.user)
    await access.audit("mcp_server.discovery_requested", server_id)
    return await get_server(server_id, access)


@router.delete("/mcp-servers/{server_id}", status_code=204)
async def disconnect(server_id: UUID, access: Access):
    """Imported tools keep working: each version pins the server's URL and settings."""
    administrator(access)
    await one(access, "DELETE FROM mcp_servers WHERE tenant_id=:tenant AND id=:id RETURNING id", id=server_id)
    await access.audit("mcp_server.disconnected", server_id)
    return Response(status_code=204)


@router.post("/mcp-servers/{server_id}/tools")
async def import_tools(server_id: UUID, body: ImportInput, access: Access, response: Response):
    """Import discovered tools as tool versions. Importing an unchanged tool again keeps its version."""
    administrator(access)
    server = await one(access, SERVERS + " AND t.id=:id FOR UPDATE OF t", id=server_id)
    if server["status"] != "ready":
        raise DomainError(409, "mcp_not_discovered", "Discover the server's tools before importing them.")
    if endpoint(server["url"]) not in tool_hosts():
        raise DomainError(422, "tool_host_not_allowed", "The server's host is no longer an allowed tool host.")
    discovered = {entry.get("name"): entry for entry in server["tools"] if isinstance(entry, dict)}
    plans, names = [], set()
    for choice in body.tools:
        entry = discovered.get(choice.name)
        if entry is None:
            raise DomainError(422, "unknown_mcp_tool", f"The server did not list a tool named {choice.name}.")
        if entry.get("problem"):
            raise DomainError(422, "mcp_tool_unusable", f"{choice.name} cannot be imported: {entry['problem']}.")
        try:
            name = registry_name(server["name"], choice.name)
        except ValueError as exc:
            raise DomainError(422, "mcp_tool_unusable", str(exc)) from None
        if name in CATALOG or name in names:
            raise DomainError(409, "tool_name_reserved", f"{choice.name} would be named {name}, which is taken.")
        names.add(name)
        spec = McpToolSpec(server=server["name"], url=server["url"], tool=choice.name, era=server["era"],
                           read_only=choice.read_only,
                           auth=Auth.model_validate(server["auth"]) if server["auth"] else None)
        description = (entry.get("description") or entry.get("title")
                       or f"The {choice.name} tool of the {server['name']} MCP server.")
        plans.append((name, mcp_tool(name, description, entry["input_schema"], spec, choice.requires_approval,
                                     choice.timeout_seconds)))
    rows, created = [], False
    for name, tool in plans:
        row, new = await save_version(access, name, tool.metadata())
        rows.append(row)
        created = created or new
    response.status_code = 201 if created else 200
    return {"items": rows}
