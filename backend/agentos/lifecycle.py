import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import text

from .access import RunContext
from .domain import DomainError, State, TERMINAL, validate_transition
from .queries import one
from .webhooks import STATE_EVENTS

RUNS = """SELECT t.id,t.agent_version_id,t.submitter_id,t.status,t.revision,t.priority,t.deadline_at,
    t.enqueued_at,t.created_at,t.updated_at,t.input,t.output,t.failure_reason,
    CASE WHEN t.status='RETRY_WAIT' THEN t.retry_at END AS retry_at,t.schedule_id FROM runs t WHERE t.tenant_id=:tenant"""
# API reads also name the agent. Workers share RUNS through transition() and may not read
# agents, so only API read paths use this projection. Scalar subqueries keep a later
# FOR UPDATE from locking the version and agent rows.
AGENT = """(SELECT v.agent_id FROM agent_versions v WHERE v.id={run}.agent_version_id) AS agent_id,
    (SELECT a.name FROM agent_versions v JOIN agents a ON a.id=v.agent_id
     WHERE v.id={run}.agent_version_id) AS agent_name"""
SCHEDULE = "(SELECT s.name FROM schedules s WHERE s.id={run}.schedule_id) AS schedule_name"
ROUTE = "(SELECT r.id FROM routes r WHERE r.run_id={run}.id) AS route_id"
RUN_VIEW = RUNS.replace(" FROM runs t ", "," + AGENT.format(run="t") + "," + SCHEDULE.format(run="t") + ","
                        + ROUTE.format(run="t") + " FROM runs t ", 1)
# A single statement creates the initial state, ordered history and wakeup. Returning through the CTE
# avoids reading the new row with an older snapshot. A deadline already past ends the run at once.
CREATE_RUN = """WITH admitted AS (
        SELECT clock_timestamp() AS ts
    ), inserted AS (INSERT INTO runs (id,tenant_id,agent_version_id,submitter_id,submission_key,request_hash,input,
        priority,deadline_at,traceparent,status,revision,enqueued_at,updated_at,schedule_id)
        SELECT :run,:tenant,:version,:user,:key,:digest,CAST(:input AS jsonb),:priority,:deadline,:parent,
            CASE WHEN :deadline <= ts THEN 'TIMED_OUT' ELSE 'QUEUED' END,2,
            CASE WHEN :deadline > ts THEN ts END,ts,CAST(:schedule AS uuid) FROM admitted RETURNING *
    ), history AS (INSERT INTO run_events(tenant_id,run_id,seq,kind,payload)
        SELECT tenant_id,id,seq,'run.state',jsonb_build_object('status',CASE seq WHEN 1 THEN 'CREATED' ELSE status END)
        FROM inserted CROSS JOIN generate_series(1,2) seq
    ), wakeup AS (INSERT INTO outbox_events(tenant_id,run_id,kind)
        SELECT tenant_id,id,'run.queued' FROM inserted WHERE status='QUEUED'
    ), deliveries AS (INSERT INTO webhook_deliveries(tenant_id,webhook_id,event,run_id,run_seq)
        SELECT i.tenant_id,w.id,'run.timed_out',i.id,2 FROM inserted i JOIN webhooks w ON w.tenant_id=i.tenant_id
        WHERE i.status='TIMED_OUT' AND w.enabled AND 'run.timed_out'=ANY(w.events)
    ) SELECT id,agent_version_id,submitter_id,status,revision,priority,deadline_at,enqueued_at,created_at,updated_at,
        input,output,failure_reason,retry_at,schedule_id,""" + AGENT.format(run="inserted") + "," + \
    SCHEDULE.format(run="inserted") + " FROM inserted"


def request_hash(version_id: UUID, run_input: dict, priority: int, deadline_at: datetime | None = None) -> str:
    """The submission's fingerprint, so a repeated key with a different request is refused."""
    normalized = {"agent_version_id": str(version_id), "input": run_input, "priority": priority,
                  "deadline_at": deadline_at.astimezone(UTC).isoformat() if deadline_at else None}
    canonical = json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def create_run(db, *, run_id: UUID, tenant: UUID, version: UUID, user: UUID, key: str, digest: str,
                     run_input: dict, priority: int, deadline: datetime, parent: str | None,
                     schedule: UUID | None = None) -> dict:
    return dict((await db.execute(text(CREATE_RUN), {
        "run": run_id, "tenant": tenant, "version": version, "user": user, "key": key, "digest": digest,
        "input": json.dumps(run_input), "priority": priority, "deadline": deadline, "parent": parent,
        "schedule": schedule})).mappings().one())
# Deliveries commit with the state change, so a webhook never reports a change that rolled back.
QUEUE_DELIVERIES = """INSERT INTO webhook_deliveries (tenant_id,webhook_id,event,run_id,run_seq)
    SELECT tenant_id,id,CAST(:event AS text),:run,:seq FROM webhooks
    WHERE tenant_id=:tenant AND enabled AND CAST(:event AS text)=ANY(events)"""


async def record_event(access: RunContext, run_id: UUID, seq: int, state: State) -> None:
    await access.db.execute(text("""INSERT INTO run_events (tenant_id,run_id,seq,kind,payload)
        VALUES (:tenant,:run,:seq,'run.state',CAST(:payload AS jsonb))"""),
        {"tenant": access.tenant, "run": run_id, "seq": seq, "payload": json.dumps({"status": state})})


async def transition(access: RunContext, run_id: UUID, expected: State, target: State,
                     expected_revision: int) -> dict:
    row = await one(access, RUNS + " AND t.id=:id FOR UPDATE", id=run_id)
    current = State(row["status"])
    if current != expected or row["revision"] != expected_revision:
        raise DomainError(409, "stale_run", "Run state has changed.")
    now = await access.db.scalar(text("SELECT clock_timestamp()"))
    if current not in TERMINAL and row["deadline_at"] <= now:
        target = State.TIMED_OUT
    elif target == State.TIMED_OUT:
        raise DomainError(409, "deadline_pending", "The run deadline has not elapsed.")
    validate_transition(current, target)
    revision = expected_revision + 1
    await access.db.execute(text("""UPDATE runs SET status=:status,revision=:revision,updated_at=:now,
        enqueued_at=CASE WHEN :status='QUEUED' THEN :now ELSE enqueued_at END WHERE id=:run"""),
        {"status": target.value, "revision": revision, "now": now, "run": run_id})
    await record_event(access, run_id, revision, target)
    if target in STATE_EVENTS:
        await access.db.execute(text(QUEUE_DELIVERIES), {"tenant": access.tenant, "run": run_id, "seq": revision,
                                                         "event": STATE_EVENTS[target]})
    if target == State.QUEUED:
        await access.db.execute(text("""INSERT INTO outbox_events (tenant_id,run_id,kind)
            VALUES (:tenant,:run,'run.queued')"""), {"tenant": access.tenant, "run": run_id})
    return await one(access, RUNS + " AND t.id=:id", id=run_id)
