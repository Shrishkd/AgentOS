"""Routing: a request written in plain language goes to the published agent best able to handle it.

A route records one request: the prompt, who asked and, once a worker decides, the chosen agent version,
why it was chosen and the run it started. Workers decide, because only they hold the model's credentials.
The route, the run and the run's first events commit together, and the run's submission key names the
route, so one request starts at most one run.

The routing model call counts toward the workspace budget like any model call: its usage is kept on the
route with the same states as usage_records.

An agent takes part in routing unless a developer turns that off for it.
"""

from alembic import op

revision = "0015_routing"
down_revision = "0014_schedules"
branch_labels = None
depends_on = None

SCOPE = "tenant_id=nullif(current_setting('agentos.tenant_id',true),'')::uuid"
WORKER_COLUMNS = ("status,method,agent_id,agent_version_id,run_id,reason,candidates,failure,model,usage_status,"
                  "input_tokens,output_tokens,reserved_cost,estimated_cost,model_error,attempts,claim_until,decided_at")


def upgrade():
    op.execute("ALTER TABLE agents ADD routable boolean NOT NULL DEFAULT true")
    op.execute("""CREATE TABLE routes (
        id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants,
        submitter_id uuid NOT NULL, submission_key text NOT NULL, request_hash text NOT NULL,
        prompt text NOT NULL CHECK (length(prompt) BETWEEN 1 AND 8000),
        priority smallint NOT NULL DEFAULT 0 CHECK (priority BETWEEN 0 AND 9),
        status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','routed','unmatched','failed')),
        -- How the agent was chosen: by the worker's model, or by matching words when no model could.
        method text CHECK (method IN ('model','keywords')),
        agent_id uuid, agent_version_id uuid, run_id uuid,
        reason text CHECK (length(reason) <= 1000),
        -- The agents the router could choose from, with their keyword scores when words decided.
        candidates jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(candidates) = 'array'),
        failure text CHECK (failure IN ('no_agents','budget_exhausted','quota_exceeded','version_unavailable',
                                        'expired','routing_attempts_exhausted')),
        -- The routing model call, if one was made.
        model text, usage_status text CHECK (usage_status IN ('reserved','reported','unknown','rejected')),
        input_tokens integer, output_tokens integer, reserved_cost numeric, estimated_cost numeric,
        model_error text,
        attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0), claim_until timestamptz,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(), decided_at timestamptz,
        CHECK ((status = 'routed') = (run_id IS NOT NULL)),
        CHECK ((status = 'pending') = (decided_at IS NULL)),
        CHECK ((status = 'failed') = (failure IS NOT NULL)),
        FOREIGN KEY (tenant_id,submitter_id) REFERENCES users (tenant_id,id),
        FOREIGN KEY (tenant_id,agent_id) REFERENCES agents (tenant_id,id),
        FOREIGN KEY (tenant_id,agent_version_id) REFERENCES agent_versions (tenant_id,id),
        FOREIGN KEY (tenant_id,run_id) REFERENCES runs (tenant_id,id),
        UNIQUE (tenant_id,id), UNIQUE (tenant_id,submission_key))""")
    op.execute("CREATE INDEX pending_routes ON routes (created_at,id) WHERE status = 'pending'")
    op.execute("CREATE INDEX routes_listing ON routes (tenant_id,created_at DESC,id DESC)")
    op.execute("CREATE UNIQUE INDEX route_runs ON routes (run_id) WHERE run_id IS NOT NULL")
    op.execute("CREATE INDEX route_usage ON routes (tenant_id,created_at) WHERE usage_status IS NOT NULL")
    op.execute("ALTER TABLE routes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE routes FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON routes TO agentos_api USING ({SCOPE}) WITH CHECK ({SCOPE})")
    op.execute("GRANT SELECT ON routes TO agentos_api")
    op.execute("""GRANT INSERT (id,tenant_id,submitter_id,submission_key,request_hash,prompt,priority)
        ON routes TO agentos_api""")
    op.execute("GRANT UPDATE (description,routable) ON agents TO agentos_api")
    # Workers claim pending routes, read the candidate agents, record the decision and start the run.
    op.execute("CREATE POLICY runtime ON routes TO agentos_worker USING (true) WITH CHECK (true)")
    op.execute(f"GRANT SELECT, UPDATE ({WORKER_COLUMNS}) ON routes TO agentos_worker")
    op.execute("GRANT SELECT (tenant_id,description,routable) ON agents TO agentos_worker")
    # The router only offers agents whose model a healthy worker serves, as the API's model list does.
    op.execute("GRANT SELECT ON model_capacity TO agentos_worker")


def downgrade():
    op.execute("REVOKE SELECT ON model_capacity FROM agentos_worker")
    op.execute("REVOKE SELECT (tenant_id,description,routable) ON agents FROM agentos_worker")
    op.execute("REVOKE UPDATE (description,routable) ON agents FROM agentos_api")
    op.execute("DROP TABLE routes")
    op.execute("ALTER TABLE agents DROP COLUMN routable")
