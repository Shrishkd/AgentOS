"""Workspace MCP servers, discovered by workers.

The API registers a server and requests discovery. Only workers reach the network and open
workspace secrets, so a worker lists the server's tools and stores them for review. Tools that an
administrator imports become ordinary tool versions that pin the server's URL and settings.
"""

from alembic import op

revision = "0011_mcp_servers"
down_revision = "0010_workspace_secrets"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE mcp_servers (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants,
        name text NOT NULL CHECK (name ~ '^[a-z][a-z0-9]{1,15}$'),
        url text NOT NULL CHECK (url ~ '^https://' AND length(url) <= 2048),
        auth jsonb,
        status text NOT NULL DEFAULT 'requested' CHECK (status IN ('requested','syncing','ready','failed')),
        requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        synced_at timestamptz, sync_error text, era text CHECK (era IN ('modern','legacy')),
        protocol_version text, server_info jsonb, tools jsonb NOT NULL DEFAULT '[]',
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by uuid NOT NULL,
        FOREIGN KEY (tenant_id,updated_by) REFERENCES users (tenant_id,id),
        UNIQUE (tenant_id,name), UNIQUE (tenant_id,id))""")
    op.execute("CREATE INDEX mcp_servers_listing ON mcp_servers (tenant_id,created_at DESC,id DESC)")
    op.execute("CREATE INDEX mcp_discovery_queue ON mcp_servers (requested_at) WHERE status IN ('requested','syncing')")
    op.execute("ALTER TABLE mcp_servers ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mcp_servers FORCE ROW LEVEL SECURITY")
    scope = "tenant_id=nullif(current_setting('agentos.tenant_id',true),'')::uuid"
    op.execute(f"CREATE POLICY tenant_scope ON mcp_servers TO agentos_api USING ({scope}) WITH CHECK ({scope})")
    op.execute("CREATE POLICY runtime ON mcp_servers TO agentos_worker USING (true) WITH CHECK (true)")
    op.execute("GRANT SELECT ON mcp_servers TO agentos_api, agentos_worker")
    op.execute("GRANT INSERT (tenant_id,name,url,auth,updated_by) ON mcp_servers TO agentos_api")
    op.execute("GRANT UPDATE (status,requested_at,updated_at,updated_by) ON mcp_servers TO agentos_api")
    op.execute("GRANT DELETE ON mcp_servers TO agentos_api")
    op.execute("""GRANT UPDATE (status,synced_at,sync_error,era,protocol_version,server_info,tools,updated_at)
        ON mcp_servers TO agentos_worker""")


def downgrade():
    op.execute("DROP TABLE mcp_servers")
