"""Process-local worker counters. Durable execution metrics come from the API's database views."""
from prometheus_client import Counter, start_http_server

from .scheduler import ClaimOutcome

CLAIMS = Counter("agentos_worker_claim_attempts", "Admission transactions by outcome.", ["outcome"])
WAKEUPS = Counter("agentos_worker_wakeups", "Broker wakeups consumed by a slot, by whether one started work.",
                  ["result"])

# Export every series from the first scrape so rate() has a starting sample.
for outcome in ClaimOutcome:
    CLAIMS.labels(outcome.value)
for result in ("claimed", "empty"):
    WAKEUPS.labels(result)


def serve_metrics(port: int | None) -> None:
    if port:
        start_http_server(port)
