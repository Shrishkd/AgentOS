"""Workspace budgets: a monthly spending limit in USD, alerts as spending grows, and an optional stop.

Spending is priced model usage in the current UTC calendar month: the model calls of runs, and the calls
that chose an agent for a request written in plain language (see routing.py). A reported call counts its
estimated cost. A call whose outcome is unknown counts the worst case reserved for it, because the provider may have
charged for it. Calls to a model without a configured price cannot be counted and are reported apart.

Each alert threshold, and the limit itself, alerts once a month for a given limit. The alert is recorded
in the transaction whose usage reached it, with webhook deliveries to the webhooks that subscribe, so an
alert is never lost or sent for usage that rolled back. Raising the limit arms the alerts again.

With enforcement "block", real-model spending stops at the limit. New runs of real models are refused, and
a model call that could take spending past the limit fails its run with workspace_budget_exhausted. Each
call reserves its worst case before it starts, and reservations are serialized per workspace, so calls in
flight cannot overshoot the limit together. Built-in and mock runs cost nothing and are never stopped.
"""
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text

from . import webhooks

FREE_PROVIDERS = ("builtin", "mock")
PERIOD = """SELECT date_trunc('month', clock_timestamp() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' AS start,
    (date_trunc('month', clock_timestamp() AT TIME ZONE 'UTC') + interval '1 month') AT TIME ZONE 'UTC' AS finish"""
# The cost a call counts: its estimate once reported, its reserved worst case while its outcome is unknown.
COUNTED = "CASE status WHEN 'reported' THEN estimated_cost WHEN 'unknown' THEN reserved_cost END"
# This month's model calls: those of runs, and those that routed requests. Routing keeps its call on the route.
CALLS = """(SELECT status,estimated_cost,reserved_cost,created_at FROM usage_records
    WHERE tenant_id=:tenant AND created_at>=:start
    UNION ALL SELECT usage_status,estimated_cost,reserved_cost,created_at FROM routes
    WHERE tenant_id=:tenant AND created_at>=:start AND usage_status IS NOT NULL) AS calls"""
SPENDING = """SELECT coalesce(sum(estimated_cost) FILTER (WHERE status='reported'),0) AS reported,
    coalesce(sum(reserved_cost) FILTER (WHERE status='unknown'),0) AS unconfirmed,
    coalesce(sum(reserved_cost) FILTER (WHERE status='reserved'),0) AS in_flight,
    count(*) FILTER (WHERE status='reported' AND estimated_cost IS NULL) AS unpriced
    FROM """ + CALLS
BUDGET = """SELECT monthly_limit_usd,alert_thresholds,enforcement,created_at,updated_at,updated_by
    FROM workspace_budgets WHERE tenant_id=:tenant"""
RECORD_ALERT = """INSERT INTO budget_alerts (tenant_id,period,threshold_percent,limit_usd,spent_usd,enforcement)
    VALUES (:tenant,:period,:percent,:limit,:spent,:enforcement)
    ON CONFLICT (tenant_id,period,threshold_percent,limit_usd) DO NOTHING
    RETURNING id,threshold_percent,limit_usd,spent_usd,enforcement,created_at"""
QUEUE_ALERT = """INSERT INTO webhook_deliveries (tenant_id,webhook_id,event,occurred_at,body)
    SELECT tenant_id,id,CAST(:event AS text),:at,:body FROM webhooks
    WHERE tenant_id=:tenant AND enabled AND CAST(:event AS text)=ANY(events)"""


async def period(db) -> tuple[datetime, datetime]:
    """The current UTC calendar month, by the database clock: its start and the start of the next."""
    row = (await db.execute(text(PERIOD))).one()
    return row.start, row.finish


async def spending(db, tenant, start: datetime) -> dict:
    """Month-to-date usage. spent is what the limit is compared with: reported plus unconfirmed."""
    row = dict((await db.execute(text(SPENDING), {"tenant": tenant, "start": start})).mappings().one())
    row["spent"] = row["reported"] + row["unconfirmed"]
    return row


def reached(limit: Decimal, spent: Decimal, thresholds) -> list[int]:
    """The alert thresholds, in percent of the limit, that spending has reached. 100 is the limit itself."""
    return [percent for percent in sorted({*thresholds, 100}) if spent * 100 >= limit * percent]


def event(percent: int) -> str:
    return "budget.limit_reached" if percent == 100 else "budget.threshold_reached"


def amount(value: Decimal) -> str:
    """A plain decimal string, never in exponent form, so receivers can parse it exactly."""
    text_value = format(value.normalize(), "f")
    return text_value if text_value != "-0" else "0"


def alert_data(tenant, alert: dict, start: datetime, finish: datetime) -> dict:
    return {"tenant_id": str(tenant), "budget": {
        "period": start.astimezone(UTC).strftime("%Y-%m"),
        "threshold_percent": alert["threshold_percent"],
        "monthly_limit_usd": amount(alert["limit_usd"]),
        "spent_usd": amount(alert["spent_usd"]),
        "enforcement": alert["enforcement"],
        "resets_at": webhooks.timestamp(finish)}}


async def evaluate(db, tenant) -> int:
    """Record the alerts this month's spending has reached and queue their deliveries. Returns how many
    were new. A workspace without a budget costs one primary-key read."""
    budget = (await db.execute(text(BUDGET), {"tenant": tenant})).mappings().one_or_none()
    if budget is None:
        return 0
    start, finish = await period(db)
    spent = (await spending(db, tenant, start))["spent"]
    new = 0
    for percent in reached(budget["monthly_limit_usd"], spent, budget["alert_thresholds"]):
        alert = (await db.execute(text(RECORD_ALERT), {
            "tenant": tenant, "period": start.astimezone(UTC).date(), "percent": percent,
            "limit": budget["monthly_limit_usd"], "spent": spent, "enforcement": budget["enforcement"]})
        ).mappings().one_or_none()
        if alert is None:
            continue  # Already sent this month for this limit.
        new += 1
        kind = event(percent)
        payload = webhooks.body(kind, alert["created_at"], alert_data(tenant, alert, start, finish)).decode()
        await db.execute(text(QUEUE_ALERT), {"tenant": tenant, "event": kind, "at": alert["created_at"],
                                             "body": payload})
    return new


async def allowance(db, tenant) -> Decimal | None:
    """What a model call may still reserve under a blocking budget, or None when no budget blocks.

    Holds the workspace's budget lock until the transaction ends, so a concurrent reservation waits and
    then counts this one."""
    limit = await db.scalar(text("""SELECT monthly_limit_usd FROM workspace_budgets
        WHERE tenant_id=:tenant AND enforcement='block'"""), {"tenant": tenant})
    if limit is None:
        return None
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('budget:' || :tenant, 0))"),
                     {"tenant": str(tenant)})
    start, _ = await period(db)
    usage = await spending(db, tenant, start)
    return limit - usage["spent"] - usage["in_flight"]


async def stopped_until(db, tenant) -> datetime | None:
    """When a blocking budget is used up, the time it resets. Until then no real model may run."""
    limit = await db.scalar(text("""SELECT monthly_limit_usd FROM workspace_budgets
        WHERE tenant_id=:tenant AND enforcement='block'"""), {"tenant": tenant})
    if limit is None:
        return None
    start, finish = await period(db)
    return finish if (await spending(db, tenant, start))["spent"] >= limit else None


async def blocked_until(db, tenant, version_id) -> datetime | None:
    """When a blocking budget is used up and the version would spend, the time the budget resets."""
    limit = await db.scalar(text("""SELECT b.monthly_limit_usd FROM workspace_budgets b
        JOIN agent_versions v ON v.tenant_id=b.tenant_id AND v.id=:version
        WHERE b.tenant_id=:tenant AND b.enforcement='block' AND v.provider NOT IN ('builtin','mock')"""),
        {"tenant": tenant, "version": version_id})
    if limit is None:
        return None
    start, finish = await period(db)
    return finish if (await spending(db, tenant, start))["spent"] >= limit else None
