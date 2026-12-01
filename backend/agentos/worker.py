import asyncio
import hashlib
import json
import random
from time import monotonic
from uuid import uuid4

import httpx
from nats.errors import TimeoutError as FetchTimeout

from . import probe, schedules
from .config import tool_hosts, webhook_hosts
from .runtime import CONSUMER, STREAM, log_error, pause, serve
from .scheduler import Claim, ClaimOutcome, LeaseLost, RetryScheduled, RunInterrupted, Scheduler
from .mcp_sync import discovery_loop
from .webhook_sender import delivery_loop
from .routing import Router, routing_loop
from .model_engine import ModelEngine
from .telemetry import execution_span, failed, set_outcome
from .providers import ChatAdapter, MockAdapter, ModelFailure, Prices
from .worker_metrics import CLAIMS, WAKEUPS, serve_metrics

HEALTH_MARKER = probe.MARKERS["worker"]
CONTENTION_ATTEMPTS = 20


def receipt(claim: Claim) -> dict:
    payload = json.dumps(claim.input, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return {"handler": "builtin/receipt", "input_sha256": hashlib.sha256(payload).hexdigest(),
            "worker_id": str(claim.worker), "attempt": claim.generation}


async def execute(scheduler: Scheduler, claim: Claim, models: ModelEngine | None = None):
    with execution_span("run.attempt", parent=claim.traceparent, run_id=str(claim.run),
                        worker_id=str(claim.worker), attempt=claim.generation) as span:
        await execute_attempt(scheduler, claim, models, span)


async def execute_attempt(scheduler, claim, models, span):
    if claim.spec is None or claim.spec.provider == "builtin":
        work = asyncio.create_task(asyncio.to_thread(receipt, claim))
    else:
        work = asyncio.create_task(models.run(claim))
    try:
        while not work.done():
            done, _ = await asyncio.wait({work}, timeout=scheduler.seconds / 4)
            if not done and not await scheduler.renew(claim):
                set_outcome(span, "interrupted")
                return
        try:
            output = work.result()
        except RetryScheduled:
            set_outcome(span, "paused")
            return
        except ModelFailure as exc:
            failed(span, exc.code)
            await scheduler.fail(claim, exc.code)
        except RunInterrupted:
            set_outcome(span, "interrupted")
            await scheduler.renew(claim)  # Finalize cancellation or expiry under the current fence.
        else:
            await scheduler.finish(claim, output)
    finally:
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)


async def next_claim(scheduler, worker, stop) -> Claim | None:
    """Admit the next eligible run, retrying while another claimer briefly holds its lock.

    Without the retry a slot that loses a lock race discards its wakeup and stays idle
    until the publisher's repair scan, which serialized dispatch at about one run per scan.
    """
    for attempt in range(CONTENTION_ATTEMPTS):
        claim, outcome = await scheduler.attempt(worker)
        CLAIMS.labels(outcome.value).inc()
        if not outcome.retry or stop.is_set():
            return claim
        if outcome == ClaimOutcome.CONTENDED:
            # Admission holds the lock for milliseconds. Jitter separates competing slots.
            await pause(stop, random.uniform(0.005, 0.02) * min(attempt + 1, 5))
    return None


async def slot(nc, scheduler, worker, stop, models):
    js = nc.jetstream()
    sub = await js.pull_subscribe_bind(stream=STREAM, consumer=CONSUMER)
    try:
        while not stop.is_set():
            try:
                try:
                    messages = await sub.fetch(1, timeout=1)
                except FetchTimeout:
                    continue
                msg = messages[0]
                if stop.is_set():
                    await msg.nak()
                    break
                claim = await next_claim(scheduler, worker, stop)
                # A failed database transaction leaves this delivery unacknowledged.
                await msg.ack()
                WAKEUPS.labels("claimed" if claim else "empty").inc()
                # One hint can wake several competing slots. Keep draining eligible
                # work after a win even if other slots consumed hints while locked.
                while claim:
                    await execute(scheduler, claim, models)
                    if stop.is_set() or not nc.is_connected:
                        break
                    claim = await next_claim(scheduler, worker, stop)
            except LeaseLost as exc:
                log_error("worker_fenced", exc)
            except Exception as exc:
                log_error("worker_slot_retry", exc)
                await pause(stop, 1)
    finally:
        await sub.unsubscribe()


async def worker_loop(cfg, engine, nc, stop):
    # Validate the egress allow-lists before claiming work.
    tool_hosts()
    webhook_hosts()
    serve_metrics(cfg.metrics_port)
    scheduler = Scheduler(engine, cfg.lease_seconds, cfg.remote_model or None)
    headers = {}
    if cfg.remote_model and cfg.model_api_key_file:
        key = cfg.model_api_key_file.read_text().strip()
        if not key:
            raise ValueError("Empty model API key file")
        headers["Authorization"] = "Bearer " + key
    async with httpx.AsyncClient(headers=headers, timeout=cfg.model_timeout_seconds, trust_env=False,
                                 follow_redirects=False) as client:
        adapters = {"mock": MockAdapter()}
        prices = None
        if cfg.remote_model:
            adapters["openai-compatible"] = ChatAdapter(client, cfg.model_base_url.rstrip("/") + "/chat/completions",
                                                        cfg.model_timeout_seconds, cfg.model_token_parameter)
            if cfg.model_input_usd_per_million is not None:
                prices = Prices(cfg.model_input_usd_per_million, cfg.model_output_usd_per_million)
        models = ModelEngine(scheduler, adapters, prices, cfg.model_output_cap, cfg.secrets_private_key_file)
        # Without a remote model the router matches words, so requests still reach an agent.
        router = Router(adapters.get("openai-compatible"), cfg.remote_model, prices, cfg.model_output_cap,
                        cfg.model_timeout_seconds)
        await run_slots(cfg, nc, stop, scheduler, models, router)


async def run_slots(cfg, nc, stop, scheduler, models, router=None):
    worker = uuid4()
    await scheduler.register(worker, cfg.worker_capacity)
    tasks = [asyncio.create_task(slot(nc, scheduler, worker, stop, models)) for _ in range(cfg.worker_capacity)]
    # MCP discovery, webhook delivery and routing run beside the slots, so a slow server never delays
    # heartbeats or runs.
    background = [asyncio.create_task(discovery_loop(scheduler.engine, cfg.secrets_private_key_file, stop)),
                  asyncio.create_task(delivery_loop(scheduler.engine, cfg.secrets_private_key_file, stop))]
    if router is not None:
        background.append(asyncio.create_task(routing_loop(scheduler.engine, router, stop)))
    next_cleanup = monotonic() + 60
    try:
        while not stop.is_set():
            if nc.is_closed or any(task.done() for task in tasks):
                raise RuntimeError("Worker consumer unavailable")
            try:
                await scheduler.heartbeat(worker)
                # Mirror the session's database health window for the container probe.
                probe.mark(HEALTH_MARKER, cfg.lease_seconds)
                for _ in range(8):
                    if not await scheduler.recover_one():
                        break
                for _ in range(8):
                    if not await scheduler.promote_one():
                        break
                # Every worker fires due schedules. Locked schedules are skipped, so each fires once.
                for _ in range(8):
                    if not await schedules.fire_one(scheduler.engine):
                        break
                if monotonic() >= next_cleanup:
                    await schedules.cleanup(scheduler.engine)
                    next_cleanup = monotonic() + 600
            except Exception as exc:
                log_error("worker_maintenance_retry", exc)
            await pause(stop, min(2, cfg.lease_seconds / 4))
    finally:
        stop.set()
        probe.clear(HEALTH_MARKER)
        try:
            await scheduler.drain(worker)
            await asyncio.wait(tasks, timeout=8)
        finally:
            for task in [*tasks, *background]:
                task.cancel()
            await asyncio.gather(*tasks, *background, return_exceptions=True)
        await scheduler.drain(worker, stopped=True)


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["health"]:
        # Kept for existing deployments. Prefer the lighter `python -m agentos.probe worker`.
        raise SystemExit(probe.main(["worker"]))
    asyncio.run(serve(worker_loop))
