"""API run reads name their agent; the worker's state transitions never need agent access."""
import asyncio
import json
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from agentos.access import RunContext
from agentos.domain import State
from agentos.lifecycle import RUN_VIEW, transition


async def seed(db):
    tenant, agent, version, user, run = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    await db.execute("INSERT INTO tenants(id,slug) VALUES($1,'projection')", tenant)
    await db.execute("INSERT INTO users(id,tenant_id,issuer,subject,role) VALUES($1,$2,'i','s','developer')", user, tenant)
    await db.execute("INSERT INTO agents(id,tenant_id,name) VALUES($1,$2,'Reporter')", agent, tenant)
    await db.execute("""INSERT INTO agent_versions(id,tenant_id,agent_id,number,state,instructions,provider,model,limits)
        VALUES($1,$2,$3,1,'PUBLISHED','x','builtin','receipt',$4::jsonb)""", version, tenant, agent,
                     json.dumps({"max_steps": 1, "max_tokens": 1, "timeout_seconds": 60}))
    await db.execute("""INSERT INTO runs(id,tenant_id,agent_version_id,submitter_id,submission_key,request_hash,
        input,status,revision,priority,deadline_at) VALUES($1,$2,$3,$4,'k','h','{}','QUEUED',2,0,
        now()+interval '1 hour')""", run, tenant, version, user)
    return tenant, agent, version, run


async def check(database):
    db = await database.connect()
    await db.execute("ALTER ROLE agentos_worker LOGIN PASSWORD 'worker-test'")
    admin = create_async_engine(database.url())
    worker = create_async_engine(f"postgresql+asyncpg://agentos_worker:worker-test@127.0.0.1:{database.port}/postgres")
    try:
        tenant, agent, version, run = await seed(db)
        async with admin.begin() as conn:
            row = (await conn.execute(text(RUN_VIEW + " AND t.id=:id FOR UPDATE"),
                                      {"tenant": tenant, "id": run})).mappings().one()
            assert (row["agent_id"], row["agent_name"]) == (agent, "Reporter")
            # The run is locked; its agent and version stay writable by other transactions.
            await db.execute("SET lock_timeout='2s'")
            await db.execute("UPDATE agents SET description='still writable' WHERE id=$1", agent)
            await db.execute("SELECT id FROM agent_versions WHERE id=$1 FOR UPDATE NOWAIT", version)
        # Workers claim runs through transition(), which must work without SELECT on agents.
        async with worker.begin() as conn:
            assert not await conn.scalar(text("SELECT has_table_privilege('agents','SELECT')"))
            result = await transition(RunContext(conn, tenant), run, State.QUEUED, State.RUNNING, 2)
            assert result["status"] == State.RUNNING and "agent_name" not in result
    finally:
        await worker.dispose()
        await admin.dispose()
        await db.close()


def test_api_reads_name_the_agent_and_worker_transitions_need_no_agent_access(migrated):
    asyncio.run(check(migrated))
