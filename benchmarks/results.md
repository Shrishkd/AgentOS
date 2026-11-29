# Phase 9 reliability and performance results

## Post-fix measurements (29 November 2026)

The same workloads ran against the fixed stack on 29 November 2026 at 19:29 UTC, on the same host, with the same Docker resources, two workers, four slots and the observability overlay. All 220 submissions returned HTTP 201 and all 210 receipt and multi-step runs succeeded with one attempt each. All five crash cases recovered within the 30-second target. Dispatch now meets its 2-second target in every cohort that has free capacity. [Raw observations](postfix.json)

| Workload | Submission p95 (ms) | First dispatch p50 / p95 (s) | Completion p50 / p95 (s) | Terminal runs/s |
| --- | ---: | ---: | ---: | ---: |
| Sequential submissions | 44 → **67** | 34.15 / 125.14 → **0.77 / 0.88** | 34.16 / 125.15 → **0.79 / 0.89** | 0.726 → **22.68** |
| 100-client burst | 7,551 → **619** | 35.45 / 130.54 → **0.86 / 1.22** | 35.47 / 130.56 → **0.87 / 1.23** | 0.677 → **54.59** |
| Multi-step | 430 → **58** | 16.01 / 32.16 → 15.29 / 29.16 | 29.67 / 45.78 → 29.16 / 43.11 | 0.217 → 0.232 |
| Provider timeout | 334 → **312** | 2.57 / 4.94 → **1.11 / 2.12** | 18.04 / 28.11 → **7.50 / 8.45** | 0.353 → **1.157** |

Arrows read original baseline → post-fix. The multi-step cohort is capacity-bound: ten runs of about 13 seconds each share four slots at 83% occupancy, so later runs wait for a free slot rather than for a wakeup.

| Injected fault | Lease expiry to replacement claim | Final state |
| --- | ---: | --- |
| Before model dispatch | 9.00 s | Succeeded |
| After a keyed tool effect | 6.59 s | Succeeded |
| Database interruption during lease renewal | 19.94 s | Succeeded |
| After the final checkpoint | 8.41 s | Succeeded |
| After the provider replied, before settlement | 8.24 s | Failed with `model_outcome_unknown` |

### What changed

Three changes account for the dispatch improvement. Commits `c63fa5e` and `c79b729` added a shared-lock admission fast path and let a slot keep claiming after a win. A rerun of that code still serialized some claims, and it failed the multi-step workload with an extra attempt. The remaining causes were:

- **Lost wakeups.** Competing slots lock the same tenant row with `SKIP LOCKED`. A slot that lost the race treated it as an empty queue, acknowledged its wakeup and idled until the publisher's two-second repair scan. That is the two-second completion gap measured in the baseline. The new admission counters confirm the race is common: the sequential cohort produced 145 contended admissions for 100 claims. Slots now retry a contended admission with a short jittered pause.
- **Health checks consuming the host.** Every five seconds each worker's health check started a Python interpreter, imported the full worker and opened a database engine. It took 4–6 seconds against a 4-second timeout, so working containers reported unhealthy. The extra CPU pushed fixture responses past the 1-second provider timeout. The probe now reads a marker file the worker refreshes after each heartbeat.

The burst still misses the 300 ms p95 submission target at 619 ms. All 100 clients arrive at once against three API processes with four pooled connections each. The admission insert and `prepare_submission` remain the largest SQL costs. Measure further API scaling against that queue before changing the transaction design.

## Original baseline (26 November 2026)

All 220 submissions returned HTTP 201. All 210 receipt and multi-step runs succeeded. Each of the ten runs with an injected provider timeout failed with the expected error after three attempts. Recovery stayed within the 30-second investigation target in all five crash cases. Queue dispatch exceeded the 2-second target in every workload.

The fresh-stack baseline started on 26 November 2026 at 17:08 UTC. Docker Desktop 29.9.3 had 12 logical CPUs and 3.53 GiB of memory on a Windows 11 host with an AMD Ryzen 5 5600H. The stack used PostgreSQL 17.12, k6 1.3.0, two workers, four execution slots and the observability overlay. Each workload ran once against a single tenant. [Raw observations](baseline.json) · [Reproduction and metric definitions](methodology.md)

### Latency and throughput

Values in each latency column are **p50 / p95 / p99**. The ten-run cohorts show p50 / p95 only. Submission measures the HTTP request through the gateway. Dispatch ends at the first worker claim. Completion includes queueing, execution and retries.

| Workload | Runs | Submission (ms) | First dispatch (s) | Completion (s) | Terminal runs/s | Failed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sequential submissions | 100 | 20 / 44 / 72 | 34.15 / 125.14 / 133.26 | 34.16 / 125.15 / 133.27 | 0.726 | 0% |
| 100-client burst | 100 | 6,381 / 7,551 / 7,602 | 35.45 / 130.54 / 138.64 | 35.47 / 130.56 / 138.65 | 0.677 | 0% |
| Multi-step | 10 | 252 / 430 | 16.01 / 32.16 | 29.67 / 45.78 | 0.217 | 0% |
| Provider timeout | 10 | 181 / 334 | 2.57 / 4.94 | 18.04 / 28.11 | 0.353 | 100% (injected) |

Only sequential submissions met the 300 ms p95 submission target. The tenant admission lock accounted for the most database execution time during the burst. Its 100 acquisitions accumulated 93.01 seconds across concurrent requests. This identifies contention in the transaction that protects quota enforcement and idempotency. [Admission implementation](../backend/agentos/runs.py)

The two workers split first claims 55/45 for sequential receipts and 54/46 for the burst. Both workloads occupied less than 1.5% of available slot time. Over the final 25 intervals between consecutive completions, the median gap was 2.05 seconds for sequential receipts and 2.04 seconds for the burst.

Those gaps closely match the publisher’s two-second repair interval. During the sequential drain, a database spot check found 15 queued runs, zero active attempts, zero unpublished outbox events and two healthy workers. One explanation to test is that slots consume wakeups while a claim is temporarily unavailable and then wait for the repair scan. Confirming that explanation requires counting skipped claims by reason. [Worker claim loop](../backend/agentos/worker.py) · [Scheduler](../backend/agentos/scheduler.py) · [Publisher repair scan](../backend/agentos/publisher.py)

### Resources and model usage

The peaks below are the highest sums across monitored containers within a single Docker sample. The collection includes the model fixture and gateway. k6 and the monitoring services are outside that sum. CPU percentages can exceed 100% when several cores are active.

| Workload | Samples | Slot occupancy | Peak CPU | Peak memory (MiB) |
| --- | ---: | ---: | ---: | ---: |
| Sequential submissions | 68 | 0.32% | 296.86% | 512.85 |
| 100-client burst | 69 | 1.47% | 347.03% | 517.86 |
| Multi-step | 23 | 75.42% | 281.80% | 538.57 |
| Provider timeout | 15 | 27.49% | 217.29% | 541.03 |

The multi-step cohort completed 250 model calls and 240 tool steps. The fixture reported 3,000 input tokens and 1,000 output tokens, yielding **$0.005** at the configured fixture rates. Receipt runs made no model calls. All 30 timed-out invocations had unknown usage and cost.

### Failure and redelivery checks

| Injected fault | Lease expiry to replacement claim | Final state |
| --- | ---: | --- |
| Before model dispatch | 8.14 s | Succeeded |
| After a keyed tool effect | 4.59 s | Succeeded |
| Database interruption during lease renewal | 21.52 s | Succeeded |
| After the final checkpoint | 8.74 s | Succeeded |
| After the provider replied, before settlement | 8.75 s | Failed with `model_outcome_unknown` |

The last case preserved a single unknown invocation. In the broker test, JetStream delivered the same stored message twice and PostgreSQL recorded one successful attempt. The approval suite also verified that refused, expired, cancelled, revoked and changed actions produced zero protected dispatches. [Recovery assertions](../scripts/check_recovery.py) · [Redelivery fixture](../scripts/fixtures/redelivery.py) · [Approval checks](../scripts/check_approvals.py)
