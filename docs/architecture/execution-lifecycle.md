# Execution lifecycle

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant D as PostgreSQL
    participant P as Outbox publisher
    participant J as JetStream
    participant W as Worker
    participant M as Model adapter
    C->>A: Submit version, input and idempotency key
    A->>D: Commit queued run, events and wakeup
    A-->>C: 201 with run ID
    P->>D: Read pending outbox
    P->>J: Publish wakeup with event ID
    J-->>P: Publish acknowledgement
    P->>D: Mark event published
    W->>J: Pull when a slot is free
    J-->>W: Wakeup
    W->>D: Select eligible run and commit fenced claim
    W->>J: Acknowledge wakeup
    W->>D: Reserve budget and persist model step intent
    W->>M: Call with bounded timeout
    M-->>W: Structured result and usage
    W->>D: Commit result, usage, checkpoint and event
    W->>D: Finalize run and release lease
```

## Transition contract

| From | To | Required condition |
| --- | --- | --- |
| CREATED | QUEUED | Submission transaction pins a published version and records the initial wakeup. Both creation and queueing are visible in the timeline. |
| QUEUED | RUNNING | Scheduler finds capacity and atomically creates a new lease generation and attempt. |
| RUNNING | SUCCEEDED | Final result persisted under the current lease. |
| RUNNING | FAILED | Permanent error, exhausted retry budget or unresolved external effect. Persist a reason code. |
| RUNNING | WAITING_FOR_APPROVAL | Persist pending proposal and checkpoint and release capacity in one commit. |
| WAITING_FOR_APPROVAL | QUEUED / FAILED | Approval persists the decision and resume checkpoint and enqueues. Rejection ends the run with reason `approval_rejected`. |
| RUNNING | RETRY_WAIT | Transient failure within attempt budget or expired lease recovered by the reaper. Set next eligible time and release capacity. |
| RETRY_WAIT | QUEUED | Timer reaches `available_at` and writes a new wakeup. |
| QUEUED / RETRY_WAIT | PAUSED | A developer pauses the run. It keeps its checkpoints and no worker claims it. |
| RUNNING | PAUSE_REQUESTED | A developer pauses a running run. The worker keeps its lease and finishes the step in progress. |
| PAUSE_REQUESTED | PAUSED | The worker reaches the next step boundary, before reserving or sending anything, and releases capacity. A retry that would wait parks the run as PAUSED instead. |
| PAUSE_REQUESTED | RUNNING | Resume withdraws the request before the worker reached its boundary. The run may also end or wait for approval first. |
| PAUSED | QUEUED | Resume writes a new wakeup. The next claim restores the last checkpoint. |
| QUEUED / RUNNING / RETRY_WAIT / WAITING_FOR_APPROVAL / PAUSE_REQUESTED / PAUSED | CANCEL_REQUESTED | Authorized caller requests cancellation and invalidates pending approvals. Stop admitting new operations. |
| CANCEL_REQUESTED | CANCELLED | Active owner acknowledges at a safe boundary, or control plane finalizes once no valid lease remains. |
| Any nonterminal state | TIMED_OUT | Database time reaches the absolute deadline. Invalidate lease and pending approval, release capacity. |

Terminal states are immutable. Every writer locks the run, rechecks the expected state/revision, tests the deadline with database time and commits state plus the next event sequence. A worker additionally locks and verifies the lease owner, generation and remaining validity. The timer can finalize an expired run without worker cooperation. Once an external request is in flight, cancellation or expiry cannot retract its remote effects. Preserve its operation identity for reconciliation.

Workers also fire due schedules. Each fire locks one schedule with SKIP LOCKED and, in one transaction, creates the run with a submission key that names the schedule and the scheduled time, records the outcome and moves the schedule to its next time. [Schedule runs and pause them](../operations/schedules.md)

## Fair dispatch and retries

A wakeup means the database may contain eligible work. It carries no authority to claim a particular run. Workers pull at most their available slots from a shared durable consumer. The scheduler serializes admission per tenant by locking one eligible tenant row ordered by oldest last admission, then tenant ID, skipping locked rows. It checks active leases against the tenant quota, locks a due queued run ordered by priority descending then enqueue time and ID, and locks the worker session to check its capacity. Use the same tenant → run → worker lock order for capacity changes. The claim transaction advances the tenant's last admission time and commits the lease, attempt and RUNNING transition together.

The worker acknowledges after a successful claim or a committed check finding no eligible work. After each execution the slot checks for another eligible claim while connected and accepting work. Each claim repeats tenant fairness, quota and fencing checks. A database error leaves an unacknowledged delivery available for redelivery. A bounded periodic scan emits replacement wakeups when needed. Within a tenant, sustained high priority traffic can delay lower priorities.

Use bounded exponential backoff with jitter for transient failures. Persist attempt count and due time, cap provider retry-after by remaining deadline, and avoid nested retry loops multiplying a run's budget. Validate step count, token reservation and estimated spend before every model call. If a run has a monetary limit, or its workspace budget stops spending at the limit, require a known price and reserve a worst-case cost before dispatch. The workspace check serializes reservations per tenant and counts calls in flight. Account conservatively for unknown provider usage after a timeout.
