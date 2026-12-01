"""Scheduled runs: workers start a run for each due schedule, at most once per scheduled time.

Firing happens in one transaction that locks the due schedule, decides whether this time starts a run,
records what happened and moves the schedule to its next time. The run's submission key names the
schedule and the scheduled time, so even a repeated attempt cannot start a second run for that time.

A time is skipped, with its reason recorded, when the schedule's previous run is still active and overlap
is not allowed, when the agent has no published version to run, when a stopping budget is used up, or
when the workspace's pending run limit is reached. A time more than an hour in the past, for example
after an outage, is recorded as missed instead of starting late, and the schedule continues from now.
"""
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import text

from . import budgets, cron
from .lifecycle import create_run, request_hash
from .telemetry import execution_span, traceparent

MISFIRE_GRACE = timedelta(hours=1)
CLEANUP_AFTER = "90 days"
DUE = """SELECT id,tenant_id,agent_id,agent_version_id,cron,timezone,input,priority,overlap,next_run_at,updated_by,
    clock_timestamp() AS now FROM schedules WHERE enabled AND next_run_at<=clock_timestamp()
    ORDER BY next_run_at,id LIMIT 1 FOR UPDATE SKIP LOCKED"""
# The pinned version while it is published, otherwise the agent's newest published version.
VERSION = """SELECT v.id,(v.limits->>'timeout_seconds')::int AS timeout_seconds FROM agent_versions v
    WHERE v.tenant_id=:tenant AND v.agent_id=:agent AND v.state='PUBLISHED'
    AND (CAST(:pinned AS uuid) IS NULL OR v.id=CAST(:pinned AS uuid)) ORDER BY v.number DESC LIMIT 1"""
ACTIVE_RUN = """SELECT EXISTS (SELECT FROM runs WHERE schedule_id=:schedule
    AND status NOT IN ('SUCCEEDED','FAILED','CANCELLED','TIMED_OUT'))"""
RECORD = """INSERT INTO schedule_fires (tenant_id,schedule_id,scheduled_for,manual,outcome,reason,run_id)
    VALUES (:tenant,:schedule,:at,:manual,:outcome,:reason,:run)"""


def submission_key(schedule_id: UUID, at: datetime) -> str:
    return f"schedule:{schedule_id}:{at.isoformat()}"


def next_time(expression: str, timezone: str, after: datetime) -> datetime:
    return cron.next_after(cron.parse(expression), after, cron.zone(timezone))


async def start(db, schedule: dict, at: datetime, now: datetime, key: str) -> tuple[str, str | None, UUID | None]:
    """Start the schedule's run for one time, or say why not: (outcome, reason, run_id)."""
    tenant = schedule["tenant_id"]
    version = (await db.execute(text(VERSION), {"tenant": tenant, "agent": schedule["agent_id"],
                                                "pinned": schedule["agent_version_id"]})).mappings().one_or_none()
    if version is None:
        return "skipped", "version_unavailable", None
    if schedule["overlap"] == "skip" and await db.scalar(text(ACTIVE_RUN), {"schedule": schedule["id"]}):
        return "skipped", "overlap", None
    if await budgets.blocked_until(db, tenant, version["id"]) is not None:
        return "skipped", "budget_exhausted", None
    existing = await db.scalar(text("SELECT id FROM runs WHERE tenant_id=:tenant AND submission_key=:key"),
                               {"tenant": tenant, "key": key})
    if existing is not None:
        return "started", None, existing
    # The exclusive admission gate serializes this run with API submissions near the pending limit.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('admission:' || :tenant, 0))"),
                     {"tenant": str(tenant)})
    if await db.scalar(text("SELECT pending_slots(:tenant)"), {"tenant": tenant}) <= 0:
        return "skipped", "quota_exceeded", None
    run_id = uuid4()
    with execution_span("schedule.fire", root=True, run_id=str(run_id), schedule_id=str(schedule["id"])):
        await create_run(db, run_id=run_id, tenant=tenant, version=version["id"], user=schedule["updated_by"],
                         key=key, digest=request_hash(version["id"], schedule["input"], schedule["priority"]),
                         run_input=schedule["input"], priority=schedule["priority"],
                         deadline=now + timedelta(seconds=version["timeout_seconds"]), parent=traceparent(),
                         schedule=schedule["id"])
    return "started", None, run_id


async def fire_one(engine) -> bool:
    """Handle one due schedule. Returns False when none is due."""
    async with engine.begin() as db:
        schedule = (await db.execute(text(DUE))).mappings().one_or_none()
        if schedule is None:
            return False
        at, now = schedule["next_run_at"], schedule["now"]
        if now - at > MISFIRE_GRACE:
            outcome, reason, run_id = "missed", None, None
        else:
            outcome, reason, run_id = await start(db, schedule, at, now, submission_key(schedule["id"], at))
        await db.execute(text(RECORD), {"tenant": schedule["tenant_id"], "schedule": schedule["id"], "at": at,
                                        "manual": False, "outcome": outcome, "reason": reason, "run": run_id})
        # The next time follows the later of this time and now, so an outage starts at most one late run.
        try:
            following = next_time(schedule["cron"], schedule["timezone"], max(at, now))
        except ValueError:
            # Validated when saved, but time zone data can change. Stop instead of failing every pass.
            following = None
        await db.execute(text("UPDATE schedules SET next_run_at=:next,enabled=:enabled WHERE id=:id"),
                         {"next": following, "enabled": following is not None, "id": schedule["id"]})
    return True


async def cleanup(engine) -> None:
    async with engine.begin() as db:
        await db.execute(text(f"""DELETE FROM schedule_fires WHERE id IN (SELECT id FROM schedule_fires
            WHERE created_at<clock_timestamp()-interval '{CLEANUP_AFTER}' LIMIT 500)"""))
