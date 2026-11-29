"""Expose which models healthy workers can execute, without worker or tenant details."""

from alembic import op

revision = "0009_model_capacity"
down_revision = "0008_operations"
branch_labels = None
depends_on = None


def upgrade():
    # The view runs with its owner's privileges, so the API role learns only per-model totals.
    # A NULL remote_model row counts workers that serve the built-in and mock providers only.
    op.execute("""CREATE VIEW model_capacity WITH (security_barrier=true) AS
        SELECT remote_model, count(*) AS workers, sum(capacity) AS slots FROM workers
        WHERE NOT draining AND stopped_at IS NULL AND healthy_until > now()
        GROUP BY remote_model""")
    op.execute("GRANT SELECT ON model_capacity TO agentos_api")


def downgrade():
    op.execute("DROP VIEW model_capacity")
