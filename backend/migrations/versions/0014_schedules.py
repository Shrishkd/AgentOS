"""Scheduled runs, and pausing runs between steps.

A schedule starts runs of an agent on a cron expression in an IANA time zone. Workers fire due schedules:
the run, the fire record and the schedule's next time commit together, and the run's submission key
names the schedule and the time, so each scheduled time starts at most one run.

A paused run keeps its checkpoints and resumes from them. A running one pauses at its next step boundary.
"""

from alembic import op

revision = "0014_schedules"
down_revision = "0013_budgets"
branch_labels = None
depends_on = None

STATES = "'CREATED','QUEUED','RUNNING','WAITING_FOR_APPROVAL','RETRY_WAIT','CANCEL_REQUESTED','SUCCEEDED','FAILED','CANCELLED','TIMED_OUT'"
WAITING = "'QUEUED','RETRY_WAIT','WAITING_FOR_APPROVAL'"
SCOPE = "tenant_id=nullif(current_setting('agentos.tenant_id',true),'')::uuid"
RUN_COLUMNS = ("id,tenant_id,agent_version_id,submitter_id,submission_key,request_hash,input,priority,deadline_at,"
               "traceparent,status,revision,enqueued_at,updated_at,schedule_id")


def run_states(states: str, waiting: str) -> None:
    op.execute("ALTER TABLE runs DROP CONSTRAINT runs_status_check")
    op.execute(f"ALTER TABLE runs ADD CONSTRAINT runs_status_check CHECK (status IN ({states}))")
    op.execute("DROP INDEX inactive_deadlines")
    op.execute(f"CREATE INDEX inactive_deadlines ON runs(deadline_at) WHERE status IN ({waiting})")


def upgrade():
    run_states(f"{STATES},'PAUSE_REQUESTED','PAUSED'", f"{WAITING},'PAUSED'")
    op.execute("""CREATE TABLE schedules (
        id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants,
        name text NOT NULL CHECK (length(name) BETWEEN 1 AND 128),
        agent_id uuid NOT NULL,
        -- Null follows the agent's newest published version at each run.
        agent_version_id uuid,
        cron text NOT NULL CHECK (length(cron) BETWEEN 1 AND 120),
        timezone text NOT NULL CHECK (length(timezone) BETWEEN 1 AND 64),
        input jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(input) = 'object'),
        priority smallint NOT NULL DEFAULT 0 CHECK (priority BETWEEN 0 AND 9),
        overlap text NOT NULL DEFAULT 'skip' CHECK (overlap IN ('skip','allow')),
        enabled boolean NOT NULL DEFAULT true,
        next_run_at timestamptz,
        created_by uuid NOT NULL, updated_by uuid NOT NULL,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (enabled = (next_run_at IS NOT NULL)),
        FOREIGN KEY (tenant_id,agent_id) REFERENCES agents (tenant_id,id),
        FOREIGN KEY (tenant_id,agent_version_id) REFERENCES agent_versions (tenant_id,id),
        FOREIGN KEY (tenant_id,created_by) REFERENCES users (tenant_id,id),
        FOREIGN KEY (tenant_id,updated_by) REFERENCES users (tenant_id,id),
        UNIQUE (tenant_id,id), UNIQUE (tenant_id,name))""")
    op.execute("CREATE INDEX due_schedules ON schedules (next_run_at) WHERE enabled")
    op.execute("CREATE INDEX schedules_listing ON schedules (tenant_id,created_at DESC,id DESC)")
    # A deleted schedule leaves its runs in place, no longer linked.
    op.execute("""ALTER TABLE runs ADD schedule_id uuid, ADD FOREIGN KEY (tenant_id,schedule_id)
        REFERENCES schedules (tenant_id,id) ON DELETE SET NULL (schedule_id)""")
    op.execute("""CREATE INDEX active_scheduled_runs ON runs (schedule_id)
        WHERE schedule_id IS NOT NULL AND status NOT IN ('SUCCEEDED','FAILED','CANCELLED','TIMED_OUT')""")
    # What happened at each scheduled time, including the times that started no run.
    op.execute("""CREATE TABLE schedule_fires (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL, schedule_id uuid NOT NULL,
        scheduled_for timestamptz NOT NULL, manual boolean NOT NULL DEFAULT false,
        outcome text NOT NULL CHECK (outcome IN ('started','skipped','missed')),
        reason text CHECK (reason IN ('overlap','version_unavailable','budget_exhausted','quota_exceeded')),
        run_id uuid,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK ((outcome = 'started') = (run_id IS NOT NULL) AND (outcome = 'skipped') = (reason IS NOT NULL)),
        FOREIGN KEY (tenant_id,schedule_id) REFERENCES schedules (tenant_id,id) ON DELETE CASCADE,
        FOREIGN KEY (tenant_id,run_id) REFERENCES runs (tenant_id,id))""")
    op.execute("CREATE UNIQUE INDEX one_fire_per_time ON schedule_fires (schedule_id,scheduled_for) WHERE NOT manual")
    op.execute("CREATE INDEX schedule_fires_listing ON schedule_fires (tenant_id,schedule_id,created_at DESC,id DESC)")
    op.execute("CREATE INDEX schedule_fires_cleanup ON schedule_fires (created_at)")
    for table in ("schedules", "schedule_fires"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_scope ON {table} TO agentos_api USING ({SCOPE}) WITH CHECK ({SCOPE})")
    op.execute("GRANT SELECT,DELETE ON schedules TO agentos_api")
    op.execute("""GRANT INSERT (id,tenant_id,name,agent_id,agent_version_id,cron,timezone,input,priority,overlap,enabled,
        next_run_at,created_by,updated_by) ON schedules TO agentos_api""")
    op.execute("""GRANT UPDATE (name,agent_version_id,cron,timezone,input,priority,overlap,enabled,next_run_at,
        updated_at,updated_by) ON schedules TO agentos_api""")
    op.execute("GRANT SELECT ON schedule_fires TO agentos_api")
    op.execute("GRANT INSERT (tenant_id,schedule_id,scheduled_for,manual,outcome,reason,run_id) ON schedule_fires TO agentos_api")
    # Workers fire due schedules: they read them, create the run, record the fire and set the next time.
    op.execute("CREATE POLICY runtime ON schedules TO agentos_worker USING (true) WITH CHECK (true)")
    op.execute("GRANT SELECT, UPDATE (next_run_at,enabled) ON schedules TO agentos_worker")
    op.execute("CREATE POLICY runtime ON schedule_fires TO agentos_worker USING (true) WITH CHECK (true)")
    op.execute("GRANT SELECT,DELETE ON schedule_fires TO agentos_worker")
    op.execute("""GRANT INSERT (tenant_id,schedule_id,scheduled_for,manual,outcome,reason,run_id)
        ON schedule_fires TO agentos_worker""")
    op.execute(f"GRANT INSERT ({RUN_COLUMNS}) ON runs TO agentos_worker")
    # The fire takes the tenant's admission gate, as API submissions do near the pending limit.
    op.execute("GRANT EXECUTE ON FUNCTION pending_slots(uuid) TO agentos_worker")


def downgrade():
    # Older code knows neither state. Paused runs resume, and runs waiting to pause keep running.
    op.execute("""WITH resumed AS (UPDATE runs SET status=CASE status WHEN 'PAUSED' THEN 'QUEUED' ELSE 'RUNNING' END,
        revision=revision+1,updated_at=clock_timestamp(),
        enqueued_at=CASE WHEN status='PAUSED' THEN clock_timestamp() ELSE enqueued_at END
        WHERE status IN ('PAUSED','PAUSE_REQUESTED') RETURNING tenant_id,id,revision,status),
        events AS (INSERT INTO run_events(tenant_id,run_id,seq,kind,payload)
        SELECT tenant_id,id,revision,'run.state',jsonb_build_object('status',status) FROM resumed)
        INSERT INTO outbox_events(tenant_id,run_id,kind) SELECT tenant_id,id,'run.queued' FROM resumed
        WHERE status='QUEUED'""")
    op.execute("REVOKE EXECUTE ON FUNCTION pending_slots(uuid) FROM agentos_worker")
    op.execute(f"REVOKE INSERT ({RUN_COLUMNS}) ON runs FROM agentos_worker")
    op.execute("DROP TABLE schedule_fires")
    op.execute("DROP INDEX active_scheduled_runs")
    op.execute("ALTER TABLE runs DROP COLUMN schedule_id")
    op.execute("DROP TABLE schedules")
    run_states(STATES, WAITING)
