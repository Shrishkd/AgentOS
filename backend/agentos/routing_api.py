"""Requests in plain language: the router chooses the agent, so callers never need to name one.

POST /routes records the request. A worker then chooses an agent, by asking its model or by matching words,
and starts an ordinary run of that agent's newest published version. Read the route until its status
leaves pending, then follow its run like any other.
"""
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text

from . import budgets
from .access import Access
from .contracts import InputModel, Page
from .domain import DomainError, State
from .queries import Cursor, Limit, one, page
from .runs import check_rate

router = APIRouter(prefix="/v1/tenants/{tenant_id}/routes", tags=["Routing"])

Status = Literal["pending", "routed", "unmatched", "failed"]
ROUTES = """SELECT t.id,t.status,t.prompt,t.priority,t.method,t.agent_id,
    (SELECT a.name FROM agents a WHERE a.id=t.agent_id) AS agent_name,t.agent_version_id,
    (SELECT v.number FROM agent_versions v WHERE v.id=t.agent_version_id) AS agent_version_number,
    t.run_id,(SELECT r.status FROM runs r WHERE r.id=t.run_id) AS run_status,t.reason,t.failure,t.candidates,
    t.model,t.usage_status,t.input_tokens,t.output_tokens,t.estimated_cost,t.model_error,t.submitter_id,
    t.created_at,t.decided_at FROM routes t WHERE t.tenant_id=:tenant"""
# Every agent with its newest published version, and whether a worker serves that version's model.
AGENTS = """SELECT a.id AS agent_id,a.name,a.description,a.routable,v.id AS version_id,v.number AS version_number,
    v.provider,v.model,ARRAY(SELECT t.name FROM version_tools g JOIN tool_registry t ON t.tenant_id=g.tenant_id
        AND t.id=g.tool_version_id WHERE g.agent_version_id=v.id AND t.enabled ORDER BY t.name) AS tools,
    EXISTS (SELECT FROM model_capacity m WHERE m.remote_model=v.model) AS served
    FROM agents a LEFT JOIN LATERAL (SELECT * FROM agent_versions x WHERE x.tenant_id=a.tenant_id
        AND x.agent_id=a.id AND x.state='PUBLISHED' ORDER BY x.number DESC LIMIT 1) v ON true
    WHERE a.tenant_id=:tenant ORDER BY a.name LIMIT 500"""
# Whether any agent could be chosen once a worker serves its model. A worker that is only restarting does not
# refuse requests: they wait, and expire if no worker routes them in time.
ROUTABLE = """SELECT EXISTS (SELECT FROM agents a CROSS JOIN LATERAL (SELECT x.provider FROM agent_versions x
    WHERE x.tenant_id=a.tenant_id AND x.agent_id=a.id AND x.state='PUBLISHED' ORDER BY x.number DESC LIMIT 1) v
    WHERE a.tenant_id=:tenant AND a.routable AND v.provider='openai-compatible')"""


class RouteInput(InputModel):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    priority: int = Field(default=0, ge=0, le=9, strict=True)


class Considered(BaseModel):
    """An agent the router could choose from. score is set when words decided."""
    agent_id: UUID
    name: str
    version_id: UUID
    version: int
    score: int | None = None


class Route(BaseModel):
    id: UUID
    status: Status
    prompt: str
    priority: int
    # model: the worker's model chose. keywords: words matched, because no model could choose.
    method: Literal["model", "keywords"] | None
    agent_id: UUID | None
    agent_name: str | None
    agent_version_id: UUID | None
    agent_version_number: int | None
    run_id: UUID | None
    run_status: State | None
    reason: str | None
    # Why no run started: no_agents, budget_exhausted, quota_exceeded, version_unavailable, expired or
    # routing_attempts_exhausted.
    failure: str | None
    candidates: list[Considered]
    # The routing model call, if one was made. It counts toward the workspace budget.
    model: str | None
    usage_status: str | None
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost: Decimal | None
    model_error: str | None
    submitter_id: UUID
    created_at: datetime
    decided_at: datetime | None


class Candidate(BaseModel):
    agent_id: UUID
    name: str
    description: str
    routable: bool
    version_id: UUID | None
    version_number: int | None
    provider: str | None
    model: str | None
    tools: list[str]
    # Whether the router offers the agent now. problem says why not: routing_off, no_published_version,
    # structured_input (mock and built-in versions) or model_unserved.
    eligible: bool
    problem: str | None


class Candidates(BaseModel):
    items: list[Candidate]


def digest(body: RouteInput) -> str:
    canonical = json.dumps({"prompt": body.prompt, "priority": body.priority}, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def problem(row) -> str | None:
    if not row["routable"]:
        return "routing_off"
    if row["version_id"] is None:
        return "no_published_version"
    if row["provider"] != "openai-compatible":
        return "structured_input"
    return None if row["served"] else "model_unserved"


async def existing(access, key: str, fingerprint: str) -> dict | None:
    row = (await access.db.execute(text("""SELECT id,request_hash FROM routes
        WHERE tenant_id=:tenant AND submission_key=:key"""), {"tenant": access.tenant, "key": key})).mappings().first()
    if row is None:
        return None
    if row["request_hash"] != fingerprint:
        raise DomainError(409, "idempotency_conflict", "The key belongs to a different request.")
    return await one(access, ROUTES + " AND t.id=:id", id=row["id"])


@router.post("", response_model=Route, status_code=202, responses={200: {"model": Route}})
async def submit(body: RouteInput, request: Request, response: Response, access: Access,
                 key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                            pattern=r"^[!-~]+$")]):
    """Ask for something in plain language. A worker chooses the agent and starts its run.

    Answers 202 with the pending route, or 200 with the first route when the key repeats."""
    access.require_developer()
    fingerprint = digest(body)
    if (repeated := await existing(access, key, fingerprint)) is not None:
        response.status_code = 200
        return repeated
    if not await access.db.scalar(text(ROUTABLE), {"tenant": access.tenant}):
        raise DomainError(422, "no_routable_agents", "No agent can take requests in plain language yet. Publish a "
                          "version that uses a real model, and keep routing on for its agent.")
    resets = await budgets.stopped_until(access.db, access.tenant)
    if resets is not None:
        raise DomainError(429, "budget_exhausted", "The workspace's monthly budget is used up, so requests to "
                          f"real-model agents are refused until it resets on {resets:%Y-%m-%d} (UTC).")
    rate = await access.db.scalar(text("SELECT submissions_per_minute FROM tenants WHERE id=:tenant"),
                                  {"tenant": access.tenant})
    await check_rate(request, access.tenant, rate)
    route_id = await access.db.scalar(text("""INSERT INTO routes
        (id,tenant_id,submitter_id,submission_key,request_hash,prompt,priority)
        VALUES (:id,:tenant,:user,:key,:digest,:prompt,:priority)
        ON CONFLICT (tenant_id,submission_key) DO NOTHING RETURNING id"""),
        {"id": uuid4(), "tenant": access.tenant, "user": access.user, "key": key, "digest": fingerprint,
         "prompt": body.prompt, "priority": body.priority})
    if route_id is None:
        # A concurrent request with the same key won the insert.
        response.status_code = 200
        return await existing(access, key, fingerprint)
    await access.audit("route.created", route_id)
    response.headers["Location"] = f"/v1/tenants/{access.tenant}/routes/{route_id}"
    return await one(access, ROUTES + " AND t.id=:id", id=route_id)


@router.get("", response_model=Page[Route])
async def list_routes(access: Access, status: Status | None = None, limit: Limit = 50, cursor: Cursor = None):
    sql, params = ROUTES, {}
    if status is not None:
        sql += " AND t.status=:status"
        params["status"] = status
    return await page(access, sql, "routes", limit, cursor, **params)


@router.get("/candidates", response_model=Candidates)
async def candidates(access: Access):
    """Every agent, and whether the router can choose it now. Agents it can choose come first."""
    rows = (await access.db.execute(text(AGENTS), {"tenant": access.tenant})).mappings().all()
    items = [{**row, "tools": list(row["tools"] or []), "eligible": problem(row) is None, "problem": problem(row)}
             for row in rows]
    return {"items": sorted(items, key=lambda item: (not item["eligible"], item["name"]))}


@router.get("/{route_id}", response_model=Route)
async def get_route(route_id: UUID, access: Access):
    return await one(access, ROUTES + " AND t.id=:id", id=route_id)
