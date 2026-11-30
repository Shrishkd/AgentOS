"""Workers send queued webhook deliveries and retry them with backoff.

Sending runs beside the execution slots, like MCP discovery, so a slow receiver never delays
heartbeats or runs. A worker claims one due delivery at a time per lane and records the attempt
before any network I/O. A claim lasts longer than an attempt can, so a delivery abandoned by a stopped
worker is sent again by another: receivers see at least one delivery and deduplicate by webhook-id.
"""
import asyncio
from time import monotonic, time
from typing import NamedTuple

from sqlalchemy import text

from . import vault
from .runtime import log_error, pause
from .webhooks import TEST_EVENT, DeliveryError, Target, body, next_delay, post, run_data, sign, target, test_data

LANES = 4
CLAIM = """UPDATE webhook_deliveries d SET attempts=d.attempts+1,last_attempt_at=clock_timestamp(),
    claim_until=clock_timestamp()+interval '60 seconds'
    WHERE d.id=(SELECT id FROM webhook_deliveries WHERE status='pending' AND next_attempt_at<=clock_timestamp()
        AND (claim_until IS NULL OR claim_until<=clock_timestamp())
        ORDER BY next_attempt_at,id LIMIT 1 FOR UPDATE SKIP LOCKED)
    RETURNING d.id,d.tenant_id,d.webhook_id,d.event,d.run_id,d.run_seq,d.occurred_at,d.attempts,d.body"""
RUN = """SELECT r.id,r.agent_version_id,v.agent_id,a.name AS agent_name,r.created_at,r.failure_reason,r.output
    FROM runs r JOIN agent_versions v ON v.id=r.agent_version_id JOIN agents a ON a.id=v.agent_id WHERE r.id=:run"""
APPROVALS = """SELECT id,tool_name,risk,expires_at FROM approvals WHERE run_id=:run AND wait_seq=:seq
    ORDER BY created_at,id"""
# A finished delivery is kept for 30 days, so the delivery log explains recent failures.
CLEANUP = """DELETE FROM webhook_deliveries WHERE id IN (SELECT id FROM webhook_deliveries
    WHERE status<>'pending' AND created_at<clock_timestamp()-interval '30 days' LIMIT 500)"""
CLEANUP_SECONDS = 600
# An attempt records its result only while it still owns the delivery: not after another worker
# claimed it again or an administrator asked for it to be sent again.
FENCE = "WHERE id=:id AND attempts=:attempts AND status='pending'"


class Attempt(NamedTuple):
    row: dict
    destination: Target | None = None
    payload: bytes = b""
    secrets: list[str] = []
    failure: DeliveryError | None = None


async def signing_secrets(db, tenant, webhook, key_file) -> list[str]:
    """The current secret first, then a rotated one that is still valid."""
    rows = (await db.execute(text("""SELECT ciphertext FROM webhook_secrets WHERE webhook_id=:webhook
        AND (expires_at IS NULL OR expires_at>clock_timestamp()) ORDER BY expires_at NULLS FIRST"""),
        {"webhook": webhook})).scalars().all()
    if not rows:
        raise DeliveryError("webhook_secret_unavailable")
    try:
        private = vault.private_key(key_file.read_bytes())
        return [vault.unseal(private, bytes(sealed), vault.context(tenant, f"webhook/{webhook}")) for sealed in rows]
    except (OSError, ValueError):
        raise DeliveryError("webhook_secret_unavailable") from None


async def build(db, row, include_output: bool) -> str:
    if row["event"] == TEST_EVENT:
        data = test_data(row["tenant_id"], row["webhook_id"])
    else:
        run = (await db.execute(text(RUN), {"run": row["run_id"]})).mappings().one()
        approvals = (await db.execute(text(APPROVALS), {"run": row["run_id"], "seq": row["run_seq"]})).mappings().all()
        data = run_data(row["event"], row["tenant_id"], run, approvals, include_output)
    return body(row["event"], row["occurred_at"], data).decode()


async def prepare(engine, key_file) -> Attempt | bool:
    """Claim one due delivery and gather what sending needs, in one short transaction.

    Returns False when nothing is due and True when the claimed delivery needed no sending."""
    async with engine.begin() as db:
        row = (await db.execute(text(CLAIM))).mappings().one_or_none()
        if row is None:
            return False
        params = {"id": row["id"], "attempts": row["attempts"]}
        hook = (await db.execute(text("SELECT url,enabled,include_output FROM webhooks WHERE id=:id"),
                                 {"id": row["webhook_id"]})).mappings().one()
        if not hook["enabled"] and row["event"] != TEST_EVENT:
            # Paused or stopped by its receiver: the event is recorded as not sent, and can be sent again later.
            await db.execute(text(f"""UPDATE webhook_deliveries SET status='failed',error='webhook_disabled',
                claim_until=NULL {FENCE}"""), params)
            return True
        payload = row["body"]
        if payload is None:
            payload = await build(db, row, hook["include_output"])
            await db.execute(text(f"UPDATE webhook_deliveries SET body=:body {FENCE}"), {**params, "body": payload})
        try:
            destination = target(hook["url"])
            secrets = await signing_secrets(db, row["tenant_id"], row["webhook_id"], key_file)
        except DeliveryError as exc:
            return Attempt(row, failure=exc)
        except ValueError:
            return Attempt(row, failure=DeliveryError("webhook_destination_denied"))
    return Attempt(row, destination, payload.encode(), secrets)


async def record(engine, row, status: int | None, failure: DeliveryError | None) -> None:
    params = {"id": row["id"], "attempts": row["attempts"]}
    async with engine.begin() as db:
        if failure is None:
            await db.execute(text(f"""UPDATE webhook_deliveries SET status='delivered',delivered_at=clock_timestamp(),
                response_status=:status,error=NULL,claim_until=NULL {FENCE}"""), {**params, "status": status})
            return
        if failure.code == "receiver_gone":
            # 410 Gone: the receiver asks for no more deliveries.
            delay = None
            await db.execute(text("""UPDATE webhooks SET enabled=false,disabled_reason='receiver_gone',
                updated_at=clock_timestamp() WHERE id=:webhook AND enabled"""), {"webhook": row["webhook_id"]})
        else:
            delay = next_delay(row["attempts"], failure.retry_after)
        values = {**params, "status": failure.status, "error": failure.code}
        if delay is None:
            await db.execute(text(f"""UPDATE webhook_deliveries SET status='failed',response_status=:status,
                error=:error,claim_until=NULL {FENCE}"""), values)
        else:
            await db.execute(text(f"""UPDATE webhook_deliveries SET response_status=:status,error=:error,
                claim_until=NULL,next_attempt_at=clock_timestamp()+make_interval(secs => :delay) {FENCE}"""),
                {**values, "delay": delay})


async def deliver_one(engine, key_file) -> bool:
    """Send one due delivery. Returns False when none is waiting."""
    attempt = await prepare(engine, key_file)
    if isinstance(attempt, bool):
        return attempt
    status, failure = None, attempt.failure
    if failure is None:
        message, stamp = str(attempt.row["id"]), int(time())
        headers = {"webhook-id": message, "webhook-timestamp": str(stamp),
                   "webhook-signature": sign(attempt.secrets, message, stamp, attempt.payload)}
        try:
            status = await post(attempt.destination, attempt.payload, headers)
        except DeliveryError as exc:
            failure = exc
    await record(engine, attempt.row, status, failure)
    return True


async def lane(engine, key_file, stop: asyncio.Event, cleanup: bool) -> None:
    """Never ends a worker: a failed attempt is logged and the next one follows."""
    next_cleanup = monotonic() + 30
    while not stop.is_set():
        try:
            worked = await deliver_one(engine, key_file)
            if cleanup and monotonic() >= next_cleanup:
                async with engine.begin() as db:
                    await db.execute(text(CLEANUP))
                next_cleanup = monotonic() + CLEANUP_SECONDS
        except Exception as exc:
            log_error("webhook_delivery_retry", exc)
            worked = False
        if not worked:
            await pause(stop, 1)


async def delivery_loop(engine, key_file, stop: asyncio.Event, lanes: int = LANES) -> None:
    await asyncio.gather(*(lane(engine, key_file, stop, cleanup=index == 0) for index in range(lanes)))
