import json
from uuid import UUID

from sqlalchemy import text

from .access import RunContext
from .domain import DomainError, State, TERMINAL, validate_transition
from .queries import one
from .webhooks import STATE_EVENTS

RUNS = """SELECT t.id,t.agent_version_id,t.submitter_id,t.status,t.revision,t.priority,t.deadline_at,
    t.enqueued_at,t.created_at,t.updated_at,t.input,t.output,t.failure_reason,
    CASE WHEN t.status='RETRY_WAIT' THEN t.retry_at END AS retry_at FROM runs t WHERE t.tenant_id=:tenant"""
# API reads also name the agent. Workers share RUNS through transition() and may not read
# agents, so only API read paths use this projection. Scalar subqueries keep a later
# FOR UPDATE from locking the version and agent rows.
AGENT = """(SELECT v.agent_id FROM agent_versions v WHERE v.id={run}.agent_version_id) AS agent_id,
    (SELECT a.name FROM agent_versions v JOIN agents a ON a.id=v.agent_id
     WHERE v.id={run}.agent_version_id) AS agent_name"""
RUN_VIEW = RUNS.replace(" FROM runs t ", "," + AGENT.format(run="t") + " FROM runs t ", 1)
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
