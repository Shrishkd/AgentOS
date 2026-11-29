"""A disposable PostgreSQL container migrated to the current Alembic head."""
import asyncio
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from uuid import uuid4

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from testcontainers.core.container import DockerContainer


@dataclass(frozen=True)
class Database:
    port: int
    password: str

    def url(self) -> str:
        return f"postgresql+asyncpg://postgres:{self.password}@127.0.0.1:{self.port}/postgres"

    async def connect(self) -> asyncpg.Connection:
        return await asyncpg.connect(host="127.0.0.1", port=self.port, database="postgres",
                                     user="postgres", password=self.password)


async def initialize(port, password):
    deadline = monotonic() + 60
    while True:
        try:
            db = await asyncpg.connect(host="127.0.0.1", port=port, database="postgres",
                                       user="postgres", password=password, timeout=2)
            break
        # A server that accepts TCP while still starting answers with CannotConnectNowError.
        except (OSError, asyncpg.PostgresConnectionError, asyncpg.CannotConnectNowError):
            if monotonic() >= deadline:
                raise
            await asyncio.sleep(0.25)
    try:
        await db.execute("CREATE ROLE agentos_api; CREATE ROLE agentos_worker; CREATE ROLE agentos_publisher")
    finally:
        await db.close()


@pytest.fixture
def migrated(monkeypatch, tmp_path) -> Database:
    password = uuid4().hex
    container = DockerContainer("postgres:17-alpine").with_env("POSTGRES_PASSWORD", password)
    # Docker SDK host-address form requests an ephemeral loopback-only port.
    container.ports["5432/tcp"] = ("127.0.0.1", None)
    with container:
        port = int(container.get_exposed_port(5432))
        asyncio.run(initialize(port, password))
        secret = tmp_path / "pg-password"
        secret.write_text(password, encoding="utf-8")
        for name, value in {"HOST": "127.0.0.1", "PORT": str(port), "NAME": "postgres",
                            "USER": "postgres", "PASSWORD_FILE": str(secret)}.items():
            monkeypatch.setenv("AGENTOS_DB_" + name, value)
        backend = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend / "migrations"))
        command.upgrade(cfg, "head")
        yield Database(port, password)
