"""Admission reports why it skipped work, so a lost lock race is retried instead of idling."""
import asyncio
import json
from uuid import uuid4

from sqlalchemy.ext.asyncio import create_async_engine

from agentos.scheduler import ClaimOutcome, Scheduler


async def seed(db, runs=1, concurrency=4):
    tenant, agent, version, user = uuid4(), uuid4(), uuid4(), uuid4()
    await db.execute("INSERT INTO tenants(id,slug,concurrency_limit) VALUES($1,$2,$3)", tenant, f"t-{tenant}", concurrency)
    await db.execute("INSERT INTO users(id,tenant_id,issuer,subject,role) VALUES($1,$2,'issuer','dev','developer')",
                     user, tenant)
    await db.execute("INSERT INTO agents(id,tenant_id,name) VALUES($1,$2,'receipts')", agent, tenant)
    await db.execute("""INSERT INTO agent_versions(id,tenant_id,agent_id,number,state,instructions,provider,model,limits)
        VALUES($1,$2,$3,1,'PUBLISHED','Receipt','builtin','receipt',$4::jsonb)""", version, tenant, agent,
                     json.dumps({"max_steps": 1, "max_tokens": 1, "timeout_seconds": 60}))
    for index in range(runs):
        await db.execute("""INSERT INTO runs(tenant_id,agent_version_id,submitter_id,submission_key,request_hash,input,
            status,revision,priority,deadline_at,enqueued_at) VALUES($1,$2,$3,$4,'hash','{}','QUEUED',2,0,
            clock_timestamp()+interval '1 hour',clock_timestamp())""", tenant, version, user, f"key-{index}")
    return tenant


async def check(database):
    db = await database.connect()
    engine = create_async_engine(database.url())
    try:
        scheduler = Scheduler(engine, lease_seconds=15)
        worker = uuid4()
        assert await scheduler.attempt(worker) == (None, ClaimOutcome.IDLE)

        tenant = await seed(db, runs=2, concurrency=1)
        await scheduler.register(worker, capacity=4)

        # Another claimer holds the tenant admission lock: eligible work exists but is skipped.
        async with db.transaction():
            await db.execute("SELECT id FROM tenants WHERE id=$1 FOR NO KEY UPDATE", tenant)
            claim, outcome = await scheduler.attempt(worker)
        assert (claim, outcome) == (None, ClaimOutcome.CONTENDED) and outcome.retry

        claim, outcome = await scheduler.attempt(worker)
        assert outcome == ClaimOutcome.CLAIMED and claim.tenant == tenant
        # The tenant's single execution slot is in use, so its second run is not eligible.
        assert await scheduler.attempt(worker) == (None, ClaimOutcome.IDLE)

        await scheduler.finish(claim, {"ok": True})
        await db.execute("UPDATE tenants SET concurrency_limit=4 WHERE id=$1", tenant)

        # Another claimer holds the only queued run's row lock.
        async with db.transaction():
            await db.execute("SELECT id FROM runs WHERE tenant_id=$1 AND status='QUEUED' FOR UPDATE", tenant)
            assert await scheduler.attempt(worker) == (None, ClaimOutcome.CONTENDED)

        await scheduler.drain(worker)
        assert await scheduler.attempt(worker) == (None, ClaimOutcome.WORKER_UNAVAILABLE)

        full = uuid4()
        await scheduler.register(full, capacity=1)
        claim, outcome = await scheduler.attempt(full)
        assert outcome == ClaimOutcome.CLAIMED
        await seed(db, runs=1)
        assert await scheduler.attempt(full) == (None, ClaimOutcome.WORKER_FULL)
        assert not ClaimOutcome.WORKER_FULL.retry
    finally:
        await engine.dispose()
        await db.close()


def test_claim_outcomes_distinguish_contention_from_idle_queues(migrated):
    asyncio.run(check(migrated))
