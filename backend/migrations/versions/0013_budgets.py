"""Workspace budgets: a monthly spending limit, alerts as spending crosses thresholds, and an optional stop.

Spending is summed from usage_records for the current UTC month, so the budget needs no counter of its own.
An alert is recorded once per threshold, limit and month, in the transaction that crossed it, and its
webhook deliveries are queued with it. A budget alert has no run, so its signed body is written when it is
queued instead of by the worker that sends it.
"""

from alembic import op

revision = "0013_budgets"
down_revision = "0012_webhooks"
branch_labels = None
depends_on = None

RUN_EVENTS = "'run.succeeded','run.failed','run.cancelled','run.timed_out','run.waiting_for_approval'"
BUDGET_EVENTS = "'budget.threshold_reached','budget.limit_reached'"
SCOPE = "tenant_id=nullif(current_setting('agentos.tenant_id',true),'')::uuid"


def protect(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_scope ON {table} TO agentos_api USING ({SCOPE}) WITH CHECK ({SCOPE})")


def event_checks(events: str, most: int, budget_rule: str) -> None:
    op.execute(f"""ALTER TABLE webhooks ADD CONSTRAINT webhooks_events_check
        CHECK (cardinality(events) BETWEEN 1 AND {most} AND events <@ ARRAY[{events}])""")
    op.execute(f"""ALTER TABLE webhook_deliveries ADD CONSTRAINT webhook_deliveries_event_check
        CHECK (event IN ({events},'webhook.test'))""")
    # A run event names its run and position. A test or budget event has neither.
    op.execute(f"""ALTER TABLE webhook_deliveries ADD CONSTRAINT webhook_deliveries_check
        CHECK ((event LIKE 'run.%') = (run_id IS NOT NULL) AND (run_id IS NULL) = (run_seq IS NULL){budget_rule})""")


def drop_event_checks() -> None:
    op.execute("ALTER TABLE webhooks DROP CONSTRAINT webhooks_events_check")
    op.execute("ALTER TABLE webhook_deliveries DROP CONSTRAINT webhook_deliveries_event_check")
    op.execute("ALTER TABLE webhook_deliveries DROP CONSTRAINT webhook_deliveries_check")


def upgrade():
    op.execute("""CREATE TABLE workspace_budgets (
        tenant_id uuid PRIMARY KEY REFERENCES tenants,
        monthly_limit_usd numeric NOT NULL CHECK (monthly_limit_usd > 0 AND monthly_limit_usd <= 1000000),
        alert_thresholds smallint[] NOT NULL DEFAULT '{80}' CHECK (cardinality(alert_thresholds) <= 4
            AND 1 <= ALL(alert_thresholds) AND 99 >= ALL(alert_thresholds)),
        enforcement text NOT NULL DEFAULT 'notify' CHECK (enforcement IN ('notify','block')),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_by uuid NOT NULL,
        FOREIGN KEY (tenant_id,updated_by) REFERENCES users (tenant_id,id))""")
    # One alert per threshold and limit in a month: raising the limit arms the alerts again.
    op.execute("""CREATE TABLE budget_alerts (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL REFERENCES tenants,
        period date NOT NULL CHECK (extract(day FROM period) = 1),
        threshold_percent smallint NOT NULL CHECK (threshold_percent BETWEEN 1 AND 100),
        limit_usd numeric NOT NULL, spent_usd numeric NOT NULL,
        enforcement text NOT NULL CHECK (enforcement IN ('notify','block')),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (tenant_id,period,threshold_percent,limit_usd))""")
    # Month-to-date spending reads a tenant's usage by time, so budget checks stay cheap as history grows.
    op.execute("""CREATE INDEX usage_by_tenant_time ON usage_records (tenant_id,created_at)
        INCLUDE (status,estimated_cost,reserved_cost)""")
    for table in ("workspace_budgets", "budget_alerts"):
        protect(table)
    op.execute("GRANT SELECT,DELETE ON workspace_budgets TO agentos_api")
    op.execute("""GRANT INSERT (tenant_id,monthly_limit_usd,alert_thresholds,enforcement,updated_by),
        UPDATE (monthly_limit_usd,alert_thresholds,enforcement,updated_at,updated_by)
        ON workspace_budgets TO agentos_api""")
    op.execute("GRANT SELECT ON budget_alerts TO agentos_api")
    op.execute("""GRANT INSERT (tenant_id,period,threshold_percent,limit_usd,spent_usd,enforcement)
        ON budget_alerts TO agentos_api""")
    # Workers check the budget before each model call and record alerts when a call's cost crosses one.
    op.execute("CREATE POLICY worker_read ON workspace_budgets FOR SELECT TO agentos_worker USING (true)")
    op.execute("GRANT SELECT ON workspace_budgets TO agentos_worker")
    op.execute("CREATE POLICY runtime ON budget_alerts TO agentos_worker USING (true) WITH CHECK (true)")
    op.execute("GRANT SELECT ON budget_alerts TO agentos_worker")
    op.execute("""GRANT INSERT (tenant_id,period,threshold_percent,limit_usd,spent_usd,enforcement)
        ON budget_alerts TO agentos_worker""")

    drop_event_checks()
    event_checks(f"{RUN_EVENTS},{BUDGET_EVENTS}", 7, " AND (event NOT LIKE 'budget.%' OR body IS NOT NULL)")
    for role in ("agentos_api", "agentos_worker"):
        op.execute(f"GRANT INSERT (occurred_at,body) ON webhook_deliveries TO {role}")


def downgrade():
    for role in ("agentos_api", "agentos_worker"):
        op.execute(f"REVOKE INSERT (occurred_at,body) ON webhook_deliveries FROM {role}")
    op.execute("DELETE FROM webhook_deliveries WHERE event LIKE 'budget.%'")
    # A webhook for budget events alone has nothing left to send. Others keep their run events.
    op.execute("DELETE FROM webhooks WHERE NOT EXISTS (SELECT FROM unnest(events) e WHERE e LIKE 'run.%')")
    op.execute(f"UPDATE webhooks SET events=array(SELECT e FROM unnest(events) e WHERE e LIKE 'run.%') "
               f"WHERE events && ARRAY[{BUDGET_EVENTS}]")
    drop_event_checks()
    event_checks(RUN_EVENTS, 5, "")
    op.execute("DROP INDEX usage_by_tenant_time")
    op.execute("DROP TABLE budget_alerts")
    op.execute("DROP TABLE workspace_budgets")
