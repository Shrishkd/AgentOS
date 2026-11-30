"""Workspace secrets: write-only for the API, readable only by workers.

The API role may insert, replace and delete a secret and read its metadata, but has no privilege
on the ciphertext column, so even a flaw in the API cannot read a stored secret back. Ciphertexts
are sealed to the workers' public key, which the API cannot open either.
"""

from alembic import op

revision = "0010_workspace_secrets"
down_revision = "0009_model_capacity"
branch_labels = None
depends_on = None

METADATA = "id,tenant_id,name,key_id,version,created_at,updated_at,updated_by"


def upgrade():
    op.execute("""CREATE TABLE workspace_secrets (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants,
        name text NOT NULL CHECK (name ~ '^[a-z][a-z0-9_]{1,63}$'),
        ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) BETWEEN 62 AND 8192),
        key_id text NOT NULL CHECK (key_id ~ '^[0-9a-f]{16}$'),
        version integer NOT NULL DEFAULT 1 CHECK (version > 0),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by uuid NOT NULL,
        FOREIGN KEY (tenant_id,updated_by) REFERENCES users (tenant_id,id),
        UNIQUE (tenant_id,name), UNIQUE (tenant_id,id))""")
    op.execute("CREATE INDEX workspace_secrets_listing ON workspace_secrets (tenant_id,created_at DESC,id DESC)")
    op.execute("ALTER TABLE workspace_secrets ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_secrets FORCE ROW LEVEL SECURITY")
    scope = "tenant_id=nullif(current_setting('agentos.tenant_id',true),'')::uuid"
    op.execute(f"CREATE POLICY tenant_scope ON workspace_secrets TO agentos_api USING ({scope}) WITH CHECK ({scope})")
    op.execute("CREATE POLICY worker_read ON workspace_secrets FOR SELECT TO agentos_worker USING (true)")
    op.execute(f"GRANT SELECT ({METADATA}) ON workspace_secrets TO agentos_api")
    op.execute("GRANT INSERT (tenant_id,name,ciphertext,key_id,updated_by) ON workspace_secrets TO agentos_api")
    op.execute("GRANT UPDATE (ciphertext,key_id,version,updated_at,updated_by) ON workspace_secrets TO agentos_api")
    op.execute("GRANT DELETE ON workspace_secrets TO agentos_api")
    op.execute("GRANT SELECT ON workspace_secrets TO agentos_worker")


def downgrade():
    op.execute("DROP TABLE workspace_secrets")
