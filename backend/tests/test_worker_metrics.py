from prometheus_client import generate_latest

from agentos.scheduler import ClaimOutcome
from agentos.worker_metrics import CLAIMS, WAKEUPS


def test_every_admission_outcome_is_exported_before_it_occurs():
    exposition = generate_latest().decode()
    for outcome in ClaimOutcome:
        assert f'agentos_worker_claim_attempts_total{{outcome="{outcome.value}"}}' in exposition
    for result in ("claimed", "empty"):
        assert f'agentos_worker_wakeups_total{{result="{result}"}}' in exposition
    assert CLAIMS._labelnames == ("outcome",) and WAKEUPS._labelnames == ("result",)
