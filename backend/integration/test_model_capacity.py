"""The API role sees per-model healthy capacity, never individual worker sessions."""
import asyncio
from uuid import uuid4

import asyncpg
import pytest


async def check(database):
    db = await database.connect()
    try:
        rows = [("fixture-model", 2, "healthy"), ("fixture-model", 3, "healthy"), (None, 4, "healthy"),
                ("draining-model", 2, "draining"), ("stale-model", 2, "stale"), ("stopped-model", 2, "stopped")]
        for model, capacity, state in rows:
            await db.execute("""INSERT INTO workers(id,capacity,remote_model,healthy_until,draining,stopped_at)
                VALUES($1,$2,$3,now()+CASE WHEN $4='stale' THEN interval '-1 minute' ELSE interval '1 minute' END,
                $4='draining',CASE WHEN $4='stopped' THEN now() END)""", uuid4(), capacity, model, state)
        await db.execute("SET ROLE agentos_api")
        capacity = {r["remote_model"]: (r["workers"], r["slots"])
                    for r in await db.fetch("SELECT remote_model,workers,slots FROM model_capacity")}
        assert capacity == {"fixture-model": (2, 5), None: (1, 4)}
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await db.fetch("SELECT id FROM workers")
    finally:
        await db.close()


def test_api_role_reads_only_healthy_model_totals(migrated):
    asyncio.run(check(migrated))
