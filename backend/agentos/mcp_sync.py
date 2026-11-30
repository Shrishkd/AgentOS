"""Workers discover the tools of workspace MCP servers in the background.

Discovery runs in workers because only they reach the network and open workspace secrets. A worker
claims one requested server at a time, lists its tools, and stores them for an administrator to
review. A request made again while a worker is discovering wins: the older result is discarded.
"""
import asyncio

from pydantic import ValidationError
from sqlalchemy import text

from . import mcp_client
from .http_tools import Auth
from .mcp_tools import endpoint
from .providers import ModelFailure, compact
from .runtime import log_error, pause
from .tool_gateway import open_secret

# A discovery abandoned by a stopped worker is claimed again after two minutes.
CLAIM = """UPDATE mcp_servers SET status='syncing',updated_at=clock_timestamp() WHERE id=(
    SELECT id FROM mcp_servers WHERE status='requested'
        OR (status='syncing' AND updated_at<clock_timestamp()-interval '2 minutes')
    ORDER BY requested_at LIMIT 1 FOR UPDATE SKIP LOCKED)
    RETURNING id,tenant_id,url,auth,era,requested_at"""
DISCOVERY_SECONDS = 60


async def discover_one(engine, key_file) -> bool:
    """Discover one requested server. Returns False when none is waiting."""
    async with engine.begin() as db:
        row = (await db.execute(text(CLAIM))).mappings().one_or_none()
        if row is None:
            return False
        found, error, auth, credential = None, None, None, None
        try:
            auth = Auth.model_validate(row["auth"]) if row["auth"] else None
            if auth is not None:
                credential = await open_secret(db, row["tenant_id"], auth.secret, key_file)
        except ValidationError:
            error = "mcp_protocol_error"
        except ModelFailure as exc:
            error = exc.code
    if error is None:
        try:
            async with asyncio.timeout(DISCOVERY_SECONDS):
                found = await mcp_client.discover(row["url"], endpoint(row["url"]), auth, credential, row["era"])
        except ModelFailure as exc:
            error = exc.code
        except TimeoutError:
            error = "tool_timeout"
        except ValueError:
            error = "tool_destination_denied"
    async with engine.begin() as db:
        params = {"id": row["id"], "requested": row["requested_at"]}
        if error is not None:
            await db.execute(text("""UPDATE mcp_servers SET status='failed',sync_error=:error,synced_at=clock_timestamp(),
                updated_at=clock_timestamp() WHERE id=:id AND requested_at=:requested AND status='syncing'"""),
                {**params, "error": error})
        else:
            await db.execute(text("""UPDATE mcp_servers SET status='ready',sync_error=NULL,era=:era,
                protocol_version=:version,server_info=CAST(:server AS jsonb),tools=CAST(:tools AS jsonb),
                synced_at=clock_timestamp(),updated_at=clock_timestamp()
                WHERE id=:id AND requested_at=:requested AND status='syncing'"""),
                {**params, "era": found["era"], "version": found["protocol_version"],
                 "server": compact(found["server_info"]), "tools": compact(found["tools"])})
    return True


async def discovery_loop(engine, key_file, stop: asyncio.Event) -> None:
    """Never ends a worker: a failed attempt is logged and the next one follows."""
    while not stop.is_set():
        try:
            worked = await discover_one(engine, key_file)
        except Exception as exc:
            log_error("mcp_discovery_retry", exc)
            worked = False
        if not worked:
            await pause(stop, 2)
