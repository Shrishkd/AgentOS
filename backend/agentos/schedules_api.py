"""Schedules: start an agent's runs on a cron expression in a time zone.

Every member can read schedules and what happened at each scheduled time. Developers and administrators
create, change, pause, delete and run them. A scheduled run is submitted as the member who last saved
the schedule, and a run started with Run now as the member who asked for it.
"""
import json
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field, JsonValue, field_validator, model_validator
from sqlalchemy import text

from . import cron
from .access import Access
from .contracts import InputModel, Name, Run
from .domain import DomainError
from .lifecycle import request_hash
from .queries import Cursor, Limit, one, page
from .runs import admit
from .schedules import RECORD, VERSION, next_time

router = APIRouter(prefix="/v1/tenants/{tenant_id}", tags=["Schedules"])
MAX_SCHEDULES = 50
PREVIEW_COUNT = 5
SCHEDULES = """SELECT t.id,t.name,t.agent_id,(SELECT a.name FROM agents a WHERE a.id=t.agent_id) AS agent_name,
    t.agent_version_id,(SELECT v.number FROM agent_versions v WHERE v.id=t.agent_version_id) AS agent_version_number,
    t.cron,t.timezone,t.input,t.priority,t.overlap,t.enabled,t.next_run_at,t.created_by,t.updated_by,
    t.created_at,t.updated_at,
    (SELECT jsonb_build_object('scheduled_for',f.scheduled_for,'manual',f.manual,'outcome',f.outcome,
        'reason',f.reason,'run_id',f.run_id,'created_at',f.created_at,
        'run_status',(SELECT r.status FROM runs r WHERE r.id=f.run_id))
     FROM schedule_fires f WHERE f.tenant_id=t.tenant_id AND f.schedule_id=t.id
     ORDER BY f.created_at DESC,f.id DESC LIMIT 1) AS last_fire
    FROM schedules t WHERE t.tenant_id=:tenant"""
FIRES = """SELECT t.id,t.scheduled_for,t.manual,t.outcome,t.reason,t.run_id,t.created_at,
    (SELECT r.status FROM runs r WHERE r.id=t.run_id) AS run_status
    FROM schedule_fires t WHERE t.tenant_id=:tenant AND t.schedule_id=:schedule"""


def bounded(value: dict) -> dict:
    if len(json.dumps(value, allow_nan=False, ensure_ascii=False).encode()) > 262144:
        raise ValueError("Run input exceeds 256 KiB")
    return value


def checked(expression: str, timezone: str) -> None:
    """ValueError when the expression or zone is invalid, or the schedule would never run."""
    next_time(expression, timezone, datetime.now(UTC))


class ScheduleInput(InputModel):
    name: Name
    agent_id: UUID
    # Leave out to follow the agent's newest published version at each run.
    agent_version_id: UUID | None = None
    cron: str = Field(min_length=1, max_length=120)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    input: dict[str, JsonValue] = Field(default_factory=dict)
    priority: int = Field(default=0, ge=0, le=9, strict=True)
    # skip leaves out a time while the schedule's previous run is still active.
    overlap: Literal["skip", "allow"] = "skip"
    enabled: bool = True

    @field_validator("input")
    @classmethod
    def bounded_input(cls, value):
        return bounded(value)

    @model_validator(mode="after")
    def valid_schedule(self):
        self.cron = " ".join(self.cron.split())
        checked(self.cron, self.timezone)
        return self


class ScheduleChange(InputModel):
    name: Name | None = None
    agent_version_id: UUID | None = None
    cron: str | None = Field(default=None, min_length=1, max_length=120)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    input: dict[str, JsonValue] | None = None
    priority: int | None = Field(default=None, ge=0, le=9, strict=True)
    overlap: Literal["skip", "allow"] | None = None
    enabled: bool | None = None

    @field_validator("input")
    @classmethod
    def bounded_input(cls, value):
        return value if value is None else bounded(value)

    @model_validator(mode="after")
    def valid_change(self):
        if not self.model_fields_set:
            raise ValueError("Send at least one field to change")
        # Only the version may be null, which follows the newest published one again.
        if any(getattr(self, name) is None for name in self.model_fields_set - {"agent_version_id"}):
            raise ValueError("Changed fields cannot be null, except agent_version_id")
        if self.cron is not None:
            self.cron = " ".join(self.cron.split())
        return self


def described(row) -> dict:
    schedule = dict(row)
    schedule["description"] = cron.describe(cron.parse(schedule["cron"]))
    return schedule


async def schedule_row(access, schedule_id: UUID, lock: bool = False) -> dict:
    return described(await one(access, SCHEDULES + " AND t.id=:id" + (" FOR UPDATE OF t" if lock else ""),
                               id=schedule_id))


async def pinnable(access, agent_id: UUID, version_id: UUID | None) -> None:
    await one(access, "SELECT id FROM agents WHERE tenant_id=:tenant AND id=:agent", agent=agent_id)
    if version_id is not None:
        state = await access.db.scalar(text("""SELECT state FROM agent_versions WHERE tenant_id=:tenant
            AND id=:version AND agent_id=:agent"""), {"tenant": access.tenant, "version": version_id, "agent": agent_id})
        if state != "PUBLISHED":
            raise DomainError(422, "invalid_request", "Pin a published version of this agent, or leave the version "
                              "out to follow its newest published version.")


async def free_name(access, name: str, schedule_id: UUID | None = None) -> None:
    taken = await access.db.scalar(text("""SELECT id FROM schedules WHERE tenant_id=:tenant AND name=:name
        AND id IS DISTINCT FROM CAST(:id AS uuid)"""), {"tenant": access.tenant, "name": name, "id": schedule_id})
    if taken is not None:
        raise DomainError(409, "schedule_name_conflict", "Another schedule already has this name.")


def invalid(exc: ValueError) -> DomainError:
    return DomainError(422, "invalid_request", str(exc))


@router.get("/schedules/preview")
async def preview(access: Access, cron_expression: Annotated[str, Query(alias="cron", min_length=1, max_length=120)],
                  timezone: Annotated[str, Query(min_length=1, max_length=64)] = "UTC"):
    """The expression in words and its next run times, to check a schedule before saving it."""
    try:
        parsed, zone = cron.parse(cron_expression), cron.zone(timezone)
        times = cron.upcoming(parsed, datetime.now(UTC), zone, PREVIEW_COUNT)
    except ValueError as exc:
        raise invalid(exc) from None
    return {"cron": parsed.expression, "timezone": timezone, "description": cron.describe(parsed), "next_runs": times}


@router.get("/schedules")
async def list_schedules(access: Access, agent_id: UUID | None = None, limit: Limit = 50, cursor: Cursor = None):
    sql, params = SCHEDULES, {}
    if agent_id is not None:
        sql += " AND t.agent_id=:agent"
        params["agent"] = agent_id
    result = await page(access, sql, "schedules", limit, cursor, **params)
    return {**result, "items": [described(row) for row in result["items"]]}


@router.get("/schedules/{schedule_id}")
async def get_schedule(schedule_id: UUID, access: Access):
    return await schedule_row(access, schedule_id)


@router.post("/schedules", status_code=201)
async def create(body: ScheduleInput, access: Access):
    access.require_developer()
    await pinnable(access, body.agent_id, body.agent_version_id)
    await access.db.execute(text("SELECT pg_advisory_xact_lock(hashtext('schedules:' || :tenant))"),
                            {"tenant": str(access.tenant)})
    count = await access.db.scalar(text("SELECT count(*) FROM schedules WHERE tenant_id=:tenant"),
                                   {"tenant": access.tenant})
    if count >= MAX_SCHEDULES:
        raise DomainError(409, "schedule_limit_reached", f"A workspace can have {MAX_SCHEDULES} schedules. "
                          "Delete one you no longer use.")
    await free_name(access, body.name)
    schedule_id = uuid4()
    following = next_time(body.cron, body.timezone, datetime.now(UTC)) if body.enabled else None
    await access.db.execute(text("""INSERT INTO schedules (id,tenant_id,name,agent_id,agent_version_id,cron,timezone,
        input,priority,overlap,enabled,next_run_at,created_by,updated_by)
        VALUES (:id,:tenant,:name,:agent,:version,:cron,:timezone,CAST(:input AS jsonb),:priority,:overlap,:enabled,
        :next,:user,:user)"""),
        {"id": schedule_id, "tenant": access.tenant, "name": body.name, "agent": body.agent_id,
         "version": body.agent_version_id, "cron": body.cron, "timezone": body.timezone,
         "input": json.dumps(body.input), "priority": body.priority, "overlap": body.overlap,
         "enabled": body.enabled, "next": following, "user": access.user})
    await access.audit("schedule.created", schedule_id)
    return await schedule_row(access, schedule_id)


@router.patch("/schedules/{schedule_id}")
async def change(schedule_id: UUID, body: ScheduleChange, access: Access):
    """Change a schedule, or pause and resume it with enabled. Resuming continues from now: times missed
    while it was paused do not run."""
    access.require_developer()
    current = await schedule_row(access, schedule_id, lock=True)
    fields = body.model_dump(exclude_unset=True)
    merged = {**current, **fields}
    try:
        checked(merged["cron"], merged["timezone"])
    except ValueError as exc:
        raise invalid(exc) from None
    if "agent_version_id" in fields:
        await pinnable(access, current["agent_id"], fields["agent_version_id"])
    if "name" in fields:
        await free_name(access, fields["name"], schedule_id)
    timing = {"cron", "timezone", "enabled"} & fields.keys()
    if timing and (any(fields[name] != current[name] for name in timing)):
        fields["next_run_at"] = (next_time(merged["cron"], merged["timezone"], datetime.now(UTC))
                                 if merged["enabled"] else None)
    if "input" in fields:
        fields["input"] = json.dumps(fields["input"])
    assignments = ",".join(f"{name}=CAST(:{name} AS jsonb)" if name == "input" else f"{name}=:{name}"
                           for name in fields)
    await one(access, f"""UPDATE schedules SET {assignments},updated_at=clock_timestamp(),updated_by=:user
        WHERE tenant_id=:tenant AND id=:id RETURNING id""", id=schedule_id, user=access.user, **fields)
    await access.audit("schedule.updated", schedule_id)
    return await schedule_row(access, schedule_id)


@router.delete("/schedules/{schedule_id}", status_code=204)
async def delete(schedule_id: UUID, access: Access):
    """Delete a schedule and its fire history. Its runs remain, no longer linked to it."""
    access.require_developer()
    await one(access, "DELETE FROM schedules WHERE tenant_id=:tenant AND id=:id RETURNING id", id=schedule_id)
    await access.audit("schedule.deleted", schedule_id)
    return Response(status_code=204)


@router.post("/schedules/{schedule_id}/run", response_model=Run, status_code=201)
async def run_now(schedule_id: UUID, request: Request, access: Access):
    """Start one run now with the schedule's agent, input and priority. Overlap is not checked, and the
    schedule's next time does not change."""
    access.require_developer()
    schedule = await schedule_row(access, schedule_id)
    version = (await access.db.execute(text(VERSION), {"tenant": access.tenant, "agent": schedule["agent_id"],
                                                       "pinned": schedule["agent_version_id"]})).mappings().one_or_none()
    if version is None:
        raise DomainError(409, "version_unavailable", "The schedule's agent has no published version to run.")
    run, _ = await admit(access, request, version["id"], schedule["input"], schedule["priority"], None,
                         f"schedule:{schedule_id}:manual:{uuid4()}",
                         request_hash(version["id"], schedule["input"], schedule["priority"]), schedule=schedule_id)
    await access.db.execute(text(RECORD), {"tenant": access.tenant, "schedule": schedule_id, "at": run["created_at"],
                                           "manual": True, "outcome": "started", "reason": None, "run": run["id"]})
    await access.audit("schedule.run_started", schedule_id)
    return run


@router.get("/schedules/{schedule_id}/fires")
async def fires(schedule_id: UUID, access: Access, limit: Limit = 50, cursor: Cursor = None):
    """What happened at each scheduled time, newest first: a started run, or why none started."""
    await one(access, "SELECT id FROM schedules WHERE tenant_id=:tenant AND id=:id", id=schedule_id)
    return await page(access, FIRES, "schedule_fires", limit, cursor, schedule=schedule_id)
