"""The workspace budget: every member sees this month's spending, and administrators set the limit."""
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text

from . import budgets
from .access import Access
from .contracts import InputModel
from .domain import missing
from .tools_api import administrator

router = APIRouter(prefix="/v1/tenants/{tenant_id}", tags=["Budgets"])
Percent = Annotated[int, Field(ge=1, le=99, strict=True)]


class BudgetInput(InputModel):
    monthly_limit_usd: Decimal = Field(gt=0, le=1_000_000, max_digits=13, decimal_places=6)
    # Percentages of the limit that send an alert. The limit itself always alerts.
    alert_thresholds: list[Percent] = Field(default_factory=lambda: [80], max_length=4)
    # notify only alerts. block also refuses new real-model runs and stops model calls at the limit.
    enforcement: Literal["notify", "block"] = "notify"

    @field_validator("alert_thresholds")
    @classmethod
    def distinct(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("Choose each alert threshold once")
        return sorted(value)


class Budget(BaseModel):
    monthly_limit_usd: Decimal
    alert_thresholds: list[int]
    enforcement: Literal["notify", "block"]
    created_at: datetime
    updated_at: datetime
    updated_by: UUID


class SpendingDay(BaseModel):
    day: date
    spent_usd: Decimal


class Alert(BaseModel):
    id: UUID
    threshold_percent: int
    limit_usd: Decimal
    spent_usd: Decimal
    enforcement: Literal["notify", "block"]
    created_at: datetime


class BudgetStatus(BaseModel):
    budget: Budget | None
    period_start: datetime
    period_end: datetime
    # Counted against the limit: reported cost, plus the reserved worst case of calls with an unknown outcome.
    spent_usd: Decimal
    unconfirmed_usd: Decimal
    # Reserved by calls running now. Only a blocking budget counts it, before each call.
    in_flight_usd: Decimal
    unpriced_calls: int
    remaining_usd: Decimal | None
    exhausted: bool
    # True when the limit is reached and the budget refuses real-model runs.
    blocking: bool
    days: list[SpendingDay]
    alerts: list[Alert]


async def status(access) -> dict:
    db, params = access.db, {"tenant": access.tenant}
    budget = (await db.execute(text(budgets.BUDGET), params)).mappings().one_or_none()
    start, finish = await budgets.period(db)
    usage = await budgets.spending(db, access.tenant, start)
    days = (await db.execute(text(f"""SELECT (created_at AT TIME ZONE 'UTC')::date AS day,
        coalesce(sum({budgets.COUNTED}),0) AS spent_usd FROM usage_records
        WHERE tenant_id=:tenant AND created_at>=:start GROUP BY 1 ORDER BY 1"""),
        {**params, "start": start})).mappings().all()
    alerts = (await db.execute(text("""SELECT id,threshold_percent,limit_usd,spent_usd,enforcement,created_at
        FROM budget_alerts WHERE tenant_id=:tenant AND period=:period
        ORDER BY created_at DESC,threshold_percent DESC"""), {**params, "period": start.astimezone(UTC).date()}
        )).mappings().all()
    limit = budget["monthly_limit_usd"] if budget else None
    exhausted = limit is not None and usage["spent"] >= limit
    return {"budget": dict(budget) if budget else None, "period_start": start, "period_end": finish,
            "spent_usd": usage["spent"], "unconfirmed_usd": usage["unconfirmed"], "in_flight_usd": usage["in_flight"],
            "unpriced_calls": usage["unpriced"],
            "remaining_usd": None if limit is None else max(limit - usage["spent"], 0),
            "exhausted": exhausted, "blocking": exhausted and budget["enforcement"] == "block",
            "days": [dict(day) for day in days], "alerts": [dict(alert) for alert in alerts]}


@router.get("/budget", response_model=BudgetStatus)
async def get_budget(access: Access):
    """This month's spending, the budget if one is set and the alerts it has sent this month."""
    return await status(access)


@router.put("/budget", response_model=BudgetStatus)
async def set_budget(body: BudgetInput, access: Access):
    """Set the monthly limit, alert thresholds and enforcement. Alerts the spending already reached are
    sent at once."""
    administrator(access)
    await access.db.execute(text("""INSERT INTO workspace_budgets
        (tenant_id,monthly_limit_usd,alert_thresholds,enforcement,updated_by)
        VALUES (:tenant,:limit,:thresholds,:enforcement,:user)
        ON CONFLICT (tenant_id) DO UPDATE SET monthly_limit_usd=excluded.monthly_limit_usd,
        alert_thresholds=excluded.alert_thresholds,enforcement=excluded.enforcement,
        updated_at=clock_timestamp(),updated_by=excluded.updated_by"""),
        {"tenant": access.tenant, "limit": body.monthly_limit_usd, "thresholds": body.alert_thresholds,
         "enforcement": body.enforcement, "user": access.user})
    await access.audit("budget.updated", access.tenant)
    await budgets.evaluate(access.db, access.tenant)
    return await status(access)


@router.delete("/budget", status_code=204)
async def remove_budget(access: Access):
    """Remove the budget: no more alerts, and nothing is refused. Spending is still shown."""
    administrator(access)
    removed = await access.db.scalar(text("DELETE FROM workspace_budgets WHERE tenant_id=:tenant RETURNING tenant_id"),
                                     {"tenant": access.tenant})
    if removed is None:
        raise missing()
    await access.audit("budget.removed", access.tenant)
    return Response(status_code=204)
