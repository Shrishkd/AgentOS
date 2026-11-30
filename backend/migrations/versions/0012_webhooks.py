"""Workspace webhooks: signed notifications when runs finish or wait for approval.

A run's state change and its deliveries commit together, so no event is lost or sent for a change
that rolled back. Workers send the deliveries. Signing secrets are sealed to the workers' key: the API
can store and expire one but has no privilege on the ciphertext column.
"""

from alembic import op

revision = "0012_webhooks"
down_revision = "0011_mcp_servers"
branch_labels = None
depends_on = None

EVENTS = "'run.succeeded','run.failed','run.cancelled','run.timed_out','run.waiting_for_approval'"
SCOPE = "tenant_id=nullif(current_setting('agentos.tenant_id',true),'')::uuid"


def protect(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON {table} TO agentos_api USING ({SCOPE}) WITH CHECK ({SCOPE})")


def upgrade():
    op.execute(f"""CREATE TABLE webhooks (
        id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants,
        url text NOT NULL CHECK (url ~ '^https?://' AND length(url) <= 2048),
        description text NOT NULL DEFAULT '' CHECK (length(description) <= 200),
        events text[] NOT NULL CHECK (cardinality(events) BETWEEN 1 AND 5 AND events <@ ARRAY[{EVENTS}]),
        include_output boolean NOT NULL DEFAULT false,
        enabled boolean NOT NULL DEFAULT true,
        disabled_reason text CHECK (disabled_reason IN ('receiver_gone')),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by uuid NOT NULL,
        FOREIGN KEY (tenant_id,updated_by) REFERENCES users (tenant_id,id),
        UNIQUE (tenant_id,id))""")
    op.execute("CREATE INDEX webhooks_listing ON webhooks (tenant_id,created_at DESC,id DESC)")
    # A rotated secret keeps signing until expires_at, so receivers can switch without missing events.
    op.execute("""CREATE TABLE webhook_secrets (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL, webhook_id uuid NOT NULL,
        ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) BETWEEN 62 AND 1024),
        key_id text NOT NULL CHECK (key_id ~ '^[0-9a-f]{16}$'),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(), expires_at timestamptz,
        FOREIGN KEY (tenant_id,webhook_id) REFERENCES webhooks (tenant_id,id) ON DELETE CASCADE)""")
    op.execute("CREATE UNIQUE INDEX webhook_current_secret ON webhook_secrets (webhook_id) WHERE expires_at IS NULL")
    op.execute(f"""CREATE TABLE webhook_deliveries (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL, webhook_id uuid NOT NULL,
        event text NOT NULL CHECK (event IN ({EVENTS},'webhook.test')),
        run_id uuid, run_seq integer CHECK (run_seq > 0),
        occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','delivered','failed')),
        attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(), claim_until timestamptz,
        last_attempt_at timestamptz, response_status integer, error text, delivered_at timestamptz,
        body text CHECK (octet_length(body) <= 65536),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK ((event = 'webhook.test') = (run_id IS NULL) AND (run_id IS NULL) = (run_seq IS NULL)),
        FOREIGN KEY (tenant_id,webhook_id) REFERENCES webhooks (tenant_id,id) ON DELETE CASCADE,
        FOREIGN KEY (tenant_id,run_id) REFERENCES runs (tenant_id,id))""")
    op.execute("""CREATE INDEX webhook_delivery_queue ON webhook_deliveries (next_attempt_at)
        WHERE status='pending'""")
    op.execute("""CREATE INDEX webhook_delivery_listing ON webhook_deliveries
        (tenant_id,webhook_id,created_at DESC,id DESC)""")
    op.execute("CREATE INDEX webhook_delivery_cleanup ON webhook_deliveries (created_at) WHERE status<>'pending'")
    for table in ("webhooks", "webhook_secrets", "webhook_deliveries"):
        protect(table)

    op.execute("""GRANT SELECT,DELETE ON webhooks TO agentos_api""")
    op.execute("""GRANT INSERT (id,tenant_id,url,description,events,include_output,updated_by) ON webhooks TO agentos_api""")
    op.execute("""GRANT UPDATE (url,description,events,include_output,enabled,disabled_reason,updated_at,updated_by)
        ON webhooks TO agentos_api""")
    op.execute("GRANT SELECT (id,tenant_id,webhook_id,key_id,created_at,expires_at) ON webhook_secrets TO agentos_api")
    op.execute("GRANT INSERT (tenant_id,webhook_id,ciphertext,key_id) ON webhook_secrets TO agentos_api")
    op.execute("GRANT UPDATE (expires_at) ON webhook_secrets TO agentos_api")
    op.execute("GRANT DELETE ON webhook_secrets TO agentos_api")
    op.execute("GRANT SELECT ON webhook_deliveries TO agentos_api")
    op.execute("GRANT INSERT (tenant_id,webhook_id,event,run_id,run_seq) ON webhook_deliveries TO agentos_api")
    op.execute("GRANT UPDATE (status,attempts,next_attempt_at,claim_until,error) ON webhook_deliveries TO agentos_api")

    # Workers queue deliveries when they change a run, send them and record each attempt. A receiver
    # that answers 410 Gone disables its webhook.
    op.execute("CREATE POLICY runtime ON webhooks TO agentos_worker USING (true) WITH CHECK (true)")
    op.execute("GRANT SELECT ON webhooks TO agentos_worker")
    op.execute("GRANT UPDATE (enabled,disabled_reason,updated_at) ON webhooks TO agentos_worker")
    op.execute("CREATE POLICY worker_read ON webhook_secrets FOR SELECT TO agentos_worker USING (true)")
    op.execute("GRANT SELECT ON webhook_secrets TO agentos_worker")
    op.execute("CREATE POLICY runtime ON webhook_deliveries TO agentos_worker USING (true) WITH CHECK (true)")
    op.execute("GRANT SELECT,DELETE ON webhook_deliveries TO agentos_worker")
    op.execute("GRANT INSERT (tenant_id,webhook_id,event,run_id,run_seq) ON webhook_deliveries TO agentos_worker")
    op.execute("""GRANT UPDATE (status,attempts,next_attempt_at,claim_until,last_attempt_at,response_status,error,
        delivered_at,body) ON webhook_deliveries TO agentos_worker""")
    # A payload names the run's agent, so workers may read agent names, and nothing else about agents.
    op.execute("CREATE POLICY webhook_names ON agents FOR SELECT TO agentos_worker USING (true)")
    op.execute("GRANT SELECT (id,name) ON agents TO agentos_worker")


def downgrade():
    op.execute("REVOKE SELECT (id,name) ON agents FROM agentos_worker")
    op.execute("DROP POLICY webhook_names ON agents")
    op.execute("DROP TABLE webhook_deliveries")
    op.execute("DROP TABLE webhook_secrets")
    op.execute("DROP TABLE webhooks")
