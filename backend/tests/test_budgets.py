from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from agentos.budgets import alert_data, amount, event, reached
from agentos.budgets_api import BudgetInput
from agentos.model_engine import allocation, budgeted
from agentos.providers import ModelFailure, Prices
from agentos.webhooks import BUDGET_EVENTS, EVENTS


def test_thresholds_are_reached_at_their_share_of_the_limit():
    limit = Decimal("50")
    assert reached(limit, Decimal("24.99"), [50, 80]) == []
    assert reached(limit, Decimal("25"), [80, 50]) == [50]
    assert reached(limit, Decimal("40"), [50, 80]) == [50, 80]
    # The limit always alerts, even with no thresholds, and is not repeated when listed.
    assert reached(limit, Decimal("50"), []) == [100]
    assert reached(limit, Decimal("75"), [50]) == [50, 100]
    assert [event(p) for p in (50, 100)] == ["budget.threshold_reached", "budget.limit_reached"]
    assert set(BUDGET_EVENTS) <= set(EVENTS)


@pytest.mark.parametrize("value,text", [
    (Decimal("0.000020"), "0.00002"),
    (Decimal("50.000000"), "50"),
    (Decimal("1E-7"), "0.0000001"),
    (Decimal("1234.5"), "1234.5"),
    (Decimal("-0"), "0"),
])
def test_amounts_are_plain_decimals(value, text):
    assert amount(value) == text


def test_alert_payload_describes_the_month_and_the_limit():
    tenant = uuid4()
    alert = {"threshold_percent": 80, "limit_usd": Decimal("50.00"), "spent_usd": Decimal("40.123400"),
             "enforcement": "block"}
    start, finish = datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    assert alert_data(tenant, alert, start, finish) == {"tenant_id": str(tenant), "budget": {
        "period": "2026-12", "threshold_percent": 80, "monthly_limit_usd": "50", "spent_usd": "40.1234",
        "enforcement": "block", "resets_at": "2027-01-01T00:00:00Z"}}


def test_a_blocking_budget_caps_each_call_like_a_run_cost_limit():
    prices = Prices(Decimal("1"), Decimal("4"))
    limits = {"max_tokens": 1000}
    assert allocation(limits, 100, 0, 0, prices, 512) == 512
    # 0.0002 left: 0.0001 for the prompt, then 0.0001 buys 25 output tokens at $4 per million.
    assert allocation(limits, 100, 0, 0, prices, 512, Decimal("0.0002")) == 25
    with pytest.raises(ModelFailure, match="workspace_budget_exhausted"):
        allocation(limits, 100, 0, 0, prices, 512, Decimal("0.00005"))
    with pytest.raises(ModelFailure, match="workspace_budget_exhausted"):
        allocation(limits, 100, 0, 0, prices, 512, Decimal("0.000102"))
    with pytest.raises(ModelFailure, match="pricing_unavailable"):
        allocation(limits, 100, 0, 0, None, 512, Decimal("1"))
    # The tighter of the run's limit and the workspace's allowance applies, with its own failure code.
    run_limit = {**limits, "max_cost_usd": "0.0002"}
    assert allocation(run_limit, 100, 0, 0, prices, 512, Decimal("0.00015")) == 12
    assert allocation(run_limit, 100, 0, 0, prices, 512, Decimal("5")) == 25
    with pytest.raises(ModelFailure, match="cost_budget_exhausted"):
        allocation(run_limit, 100, 0, Decimal("0.0002"), prices, 512, Decimal("5"))


def test_budget_input_is_checked_and_normalized():
    budget = BudgetInput.model_validate({"monthly_limit_usd": 25.5, "alert_thresholds": [90, 50]})
    assert (budget.monthly_limit_usd, budget.alert_thresholds, budget.enforcement) == (
        Decimal("25.5"), [50, 90], "notify")
    assert BudgetInput.model_validate({"monthly_limit_usd": "0.0001"}).alert_thresholds == [80]
    for wrong in ({"monthly_limit_usd": 0}, {"monthly_limit_usd": 2_000_000}, {"monthly_limit_usd": "0.0000001"},
                  {"monthly_limit_usd": 5, "alert_thresholds": [50, 50]},
                  {"monthly_limit_usd": 5, "alert_thresholds": [100]},
                  {"monthly_limit_usd": 5, "alert_thresholds": [10, 20, 30, 40, 50]},
                  {"monthly_limit_usd": 5, "enforcement": "stop"}, {"monthly_limit_usd": 5, "period": "week"}):
        with pytest.raises(ValidationError):
            BudgetInput.model_validate(wrong)


def test_the_limit_that_shortened_a_call_is_named():
    prices = Prices(Decimal("1"), Decimal("4"))
    limits = {"max_tokens": 1000}
    # The output cap itself is no failure of a limit: a reply that reaches it is simply too long.
    assert budgeted(limits, 100, 0, 0, prices, 512) == (512, None)
    # A smaller allowance names its limit, so an answer cut short reports the budget instead of the cap.
    assert budgeted(limits, 100, 0, 0, prices, 512, Decimal("0.0002")) == (25, "workspace_budget_exhausted")
    assert budgeted({**limits, "max_cost_usd": "0.0002"}, 100, 0, 0, prices, 512, Decimal("5")) == (
        25, "cost_budget_exhausted")
    assert budgeted(limits, 100, 600, 0, prices, 512) == (300, "token_budget_exhausted")
    assert budgeted(limits, 100, 388, 0, prices, 512) == (512, None)
