"""Verify the migrated PostgreSQL policies on a reused API-role connection."""
import asyncio
from uuid import uuid4

import asyncpg
import pytest


async def check_scope(port, password):
    db = await asyncpg.connect(host="127.0.0.1", port=port, database="postgres", user="postgres", password=password)
    try:
        first, second = uuid4(), uuid4()
        for tenant, name in ((first, "alpha"), (second, "beta")):
            await db.execute("INSERT INTO tenants(id,slug) VALUES($1,$2)", tenant, name)
            await db.execute("INSERT INTO agents(tenant_id,name) VALUES($1,$2)", tenant, name)
            await db.execute("INSERT INTO users(tenant_id,issuer,subject,role) VALUES($1,'issuer',$2,'viewer')",
                             tenant, name)
        await db.execute("SET ROLE agentos_api")
        assert not await db.fetch("SELECT name FROM agents")
        for tenant, expected in ((first, "alpha"), (second, "beta")):
            async with db.transaction():
                assert await db.fetchval("SELECT role FROM scoped_member($1,'issuer',$2)", tenant, expected) == "viewer"
                assert await db.fetchval("SELECT array_agg(name) FROM agents") == [expected]
            assert not await db.fetch("SELECT name FROM agents")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with db.transaction():
                await db.execute("SELECT set_config('agentos.tenant_id',$1,true)", str(first))
                await db.execute("INSERT INTO agents(tenant_id,name) VALUES($1,'denied')", second)
        assert not await db.fetch("SELECT name FROM agents")
    finally:
        await db.close()


def test_transaction_local_tenant_isolation(migrated):
    asyncio.run(check_scope(migrated.port, migrated.password))
