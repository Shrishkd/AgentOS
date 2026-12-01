import asyncio
import random
from decimal import Decimal
from pathlib import Path
from time import monotonic

from sqlalchemy import text

from . import budgets, checkpoints, tool_gateway
from .tool_catalog import Tool, granted
from .telemetry import execution_span, failed
from opentelemetry import trace
from .providers import (
    ACTION, Adapter, Final, ModelFailure, Prices,
    ToolCall, Usage, compact,
)
from .scheduler import Claim, RetryScheduled, Scheduler

MAX_INVOCATIONS = 3
NETWORK_TOOLS = {"web_search", "http_get", "wikipedia_summary"}


def retryable(tool: Tool) -> bool:
    """Read-only network calls get one retry after a timeout or an unreachable or busy service."""
    return (tool.name in NETWORK_TOOLS or (tool.http is not None and tool.http.method == "GET")
            or (tool.mcp is not None and tool.mcp.read_only))


def writes_once(tool: Tool) -> bool:
    """A workspace POST or an MCP tool that may change something is sent at most once."""
    return (tool.http is not None and tool.http.method == "POST") or (tool.mcp is not None and not tool.mcp.read_only)


def calls_per_turn(limits: dict) -> int:
    """Versions published before the setting existed allow one call per turn."""
    return limits.get("max_tool_calls_per_turn", 1)


def budgeted(limits, prompt, used_tokens, spent, prices, cap, allowance: Decimal | None = None):
    """Output tokens one call may request, and the failure code of the limit that set that number, or
    None when the output cap did. A run's cost limit and a blocking workspace budget each cap the call's
    worst-case cost, so both need a price for the model."""
    remaining = limits["max_tokens"] - used_tokens - prompt
    output, limiter = cap, None
    if remaining < cap:
        output, limiter = remaining, "token_budget_exhausted"
    if output < 1:
        raise ModelFailure("token_budget_exhausted")
    funds = []
    if limits.get("max_cost_usd") is not None:
        funds.append((Decimal(str(limits["max_cost_usd"])) - spent, "cost_budget_exhausted"))
    if allowance is not None:
        funds.append((allowance, "workspace_budget_exhausted"))
    for available, code in funds:
        if prices is None:
            raise ModelFailure("pricing_unavailable")
        money = available - prices.cost(prompt, 0)
        if money < 0:
            raise ModelFailure(code)
        if prices.output:
            affordable = int(money * 1_000_000 / prices.output)
            if affordable < output:
                output, limiter = affordable, code
            if output < 1:
                raise ModelFailure(code)
    return output, limiter


def allocation(limits, prompt, used_tokens, spent, prices, cap, allowance: Decimal | None = None) -> int:
    """Output tokens one call may request."""
    return budgeted(limits, prompt, used_tokens, spent, prices, cap, allowance)[0]


async def step(db, claim, ordinal, kind, request, tool=None):
    if ordinal > claim.spec.limits["max_steps"]:
        raise ModelFailure("step_limit_exceeded")
    params = {"tenant": claim.tenant, "run": claim.run, "n": ordinal, "kind": kind,
              "request": compact(request), "tool": tool}
    await db.execute(text("""INSERT INTO steps (tenant_id,run_id,ordinal,kind,request,tool_version_id)
        VALUES (:tenant,:run,:n,:kind,CAST(:request AS jsonb),:tool)
        ON CONFLICT (run_id,ordinal) DO NOTHING"""), params)
    row = (await db.execute(text("SELECT * FROM steps WHERE run_id=:run AND ordinal=:n"), params)).mappings().one()
    if row["kind"] != kind:
        raise ModelFailure("inconsistent_step_history")
    if row["status"] == "failed":
        raise ModelFailure(row["error_code"])
    return row


async def close_step(db, step_id, result=None, error=None):
    await db.execute(text("""UPDATE steps SET status=:status,result=CAST(:result AS jsonb),
        error_code=:error,ended_at=clock_timestamp() WHERE id=:id AND status='pending'"""),
        {"id": step_id, "status": "failed" if error else "completed", "result": compact(result), "error": error})


class ModelEngine:
    def __init__(self, scheduler: Scheduler, adapters: dict[str, Adapter], remote_prices: Prices | None,
                 output_cap: int, secret_key_file: Path | None = None):
        self.scheduler, self.adapters = scheduler, adapters
        self.remote_prices, self.output_cap = remote_prices, output_cap
        self.secret_key_file = secret_key_file

    async def run(self, claim: Claim) -> dict:
        async with self.scheduler.progress(claim, boundary=True) as db:
            cursor = await checkpoints.restore(db, claim)
        while not isinstance(cursor.action, Final):
            if cursor.action is None:
                with execution_span("step.model", ordinal=cursor.ordinal, provider=claim.spec.provider, run_id=str(claim.run)):
                    cursor.action = await self.model_step(claim, cursor.ordinal, cursor.messages)
            else:
                try:
                    with execution_span("step.tool", ordinal=cursor.ordinal, run_id=str(claim.run)):
                        result = await self.tool_step(claim, cursor.ordinal, cursor.pending_call,
                                                      cursor.after_pending)
                except TimeoutError:
                    # Record the failure after the interrupted transaction has rolled back.
                    raise ModelFailure("tool_timeout") from None
                cursor.applied_tool(result)
            cursor.ordinal += 1
        return {"answer": cursor.action.answer}

    async def tool_step(self, claim, ordinal, action: ToolCall, continuation: str = "model"):
        """Run one proposed call. continuation is "tool" while later calls of the turn remain."""
        error = None
        async with self.scheduler.progress(claim, boundary=True) as db:
            grant = (await granted(db, claim, action.name)).get(action.name)
            version = grant.id if grant else None
            row = await step(db, claim, ordinal, "tool", action.model_dump(), version)
            if row["status"] == "completed":
                return row["result"]
            try:
                if grant is None or row["tool_version_id"] != version:
                    raise ModelFailure("tool_not_permitted")
                tool = grant.tool
                credential = await tool_gateway.credential(db, claim, tool, self.secret_key_file)
                args = await tool_gateway.authorize(db, claim, row, tool, action)
                dispatch = await db.scalar(text("""UPDATE steps SET dispatch_count=dispatch_count+1
                    WHERE id=:id RETURNING dispatch_count"""), {"id": row["id"]})
                if writes_once(tool) and dispatch > 1:
                    # An earlier attempt may have reached the service. A write is never sent twice.
                    raise ModelFailure("tool_outcome_unknown")
                if tool.name == "save_report":
                    # The protected write, result and checkpoint commit under one run and registry lock.
                    async with asyncio.timeout(tool.timeout):
                        result = await tool_gateway.save_report(db, claim, row["id"], args)
                    await close_step(db, row["id"], result)
                    await checkpoints.save(db, claim, row, continuation)
                    return result
            except ModelFailure as exc:
                error = exc
                await close_step(db, row["id"], error=exc.code)
        if error:
            raise error
        try:
            result = await tool_gateway.read_tool(tool, row["id"], args, credential)
        except ModelFailure as exc:
            retry = retryable(tool) and dispatch < 2 and exc.code in {
                "tool_timeout", "tool_http_unavailable", "tool_http_busy"}
            async with self.scheduler.progress(claim, retry_delay=1 if retry else None, retry_outcome="tool_retry") as db:
                await db.execute(text("UPDATE steps SET last_dispatch_error=:code WHERE id=:id"),
                                 {"code": exc.code, "id": row["id"]})
                if not retry:
                    await close_step(db, row["id"], error=exc.code)
            if retry:
                raise RetryScheduled() from None
            raise
        async with self.scheduler.progress(claim) as db:
            await close_step(db, row["id"], result)
            await checkpoints.save(db, claim, row, continuation)
        return result

    async def reserve(self, db, claim, step_id, prompt, prices):
        totals = (await db.execute(text("""SELECT coalesce(sum(CASE status
            WHEN 'reported' THEN input_tokens+output_tokens WHEN 'rejected' THEN 0
            ELSE reserved_input+reserved_output END),0) AS tokens,
            coalesce(sum(CASE status WHEN 'reported' THEN estimated_cost WHEN 'rejected' THEN 0
            ELSE reserved_cost END),0) AS cost FROM usage_records WHERE run_id=:run"""),
            {"run": claim.run})).mappings().one()
        prior = (await db.execute(text("""SELECT invocation,status,error_code FROM usage_records
            WHERE step_id=:step ORDER BY invocation DESC LIMIT 1"""), {"step": step_id})).mappings().first()
        if prior and prior["status"] == "reserved":
            raise ModelFailure("model_outcome_unknown")
        number = prior["invocation"] + 1 if prior else 1
        if number > MAX_INVOCATIONS:
            raise ModelFailure(prior["error_code"] or "provider_retries_exhausted")
        # A blocking workspace budget limits what this call may reserve, together with every call in flight.
        allowance = None if claim.spec.provider in budgets.FREE_PROVIDERS else await budgets.allowance(db, claim.tenant)
        cap, limiter = budgeted(claim.spec.limits, prompt, totals["tokens"], totals["cost"], prices,
                                self.output_cap, allowance)
        invocation = await db.scalar(text("""INSERT INTO usage_records(tenant_id,run_id,step_id,invocation,
            provider,model,reserved_input,reserved_output,input_rate,output_rate,reserved_cost)
            VALUES (:tenant,:run,:step,:number,:provider,:model,:prompt,:cap,:ir,:orate,:cost) RETURNING id"""),
            {"tenant": claim.tenant, "run": claim.run, "step": step_id, "number": number,
             "provider": claim.spec.provider, "model": claim.spec.model, "prompt": prompt, "cap": cap,
             "ir": prices.input if prices else None, "orate": prices.output if prices else None,
             "cost": prices.cost(prompt, cap) if prices else None})
        return invocation, number, cap, limiter

    async def model_step(self, claim, ordinal, messages):
        spec = claim.spec
        prices = Prices(Decimal(0), Decimal(0)) if spec.provider == "mock" else self.remote_prices
        async with self.scheduler.progress(claim, boundary=True) as db:
            grants = await granted(db, claim)
            tools = [grants[name].tool.function() for name in sorted(grants)]
            row = await step(db, claim, ordinal, "model", {"messages": messages, "tools": tools})
            if row["status"] == "completed":
                return ACTION.validate_python(row["result"])
            # A retry uses the persisted prompt. Tool permissions are checked again at dispatch.
            messages, tools = row["request"]["messages"], row["request"]["tools"]
            # UTF-8 bytes plus framing allowance conservatively estimate the prompt.
            prompt = len(compact([messages, tools]).encode()) + 128
            invocation, number, cap, limiter = await self.reserve(db, claim, row["id"], prompt, prices)
            remaining = await db.scalar(text("""SELECT extract(epoch FROM
                (CAST(:deadline AS timestamptz)-clock_timestamp()))"""), {"deadline": spec.deadline})
            deadline = monotonic() + float(remaining)

        action = usage = error = request_id = None
        start = monotonic()
        try:
            if deadline <= monotonic():
                raise ModelFailure("deadline_elapsed", rejected=True)
            parallel = calls_per_turn(spec.limits)
            async with asyncio.timeout(deadline - monotonic()):
                reply = await self.adapters[spec.provider].complete(spec.model, messages, tools, cap,
                                                                    bool(tools) and parallel > 1)
            request_id = reply.request_id
            usage = reply.usage()
            action = reply.action(parallel)
            if usage.prompt_tokens > prompt or usage.completion_tokens > cap:
                raise ModelFailure("provider_usage_overrun")
        except TimeoutError:
            error = ModelFailure("deadline_elapsed")
        except ModelFailure as exc:
            # An answer cut short by a smaller allowance than the output cap reports the limit that set it,
            # such as the workspace budget, instead of the output cap.
            error = ModelFailure(limiter) if exc.code == "output_limit_exceeded" and limiter else exc
        span = trace.get_current_span()
        span.set_attribute("invocation", number)
        if error:
            failed(span, error.code)
        if usage:
            span.set_attribute("input_tokens", usage.prompt_tokens)
            span.set_attribute("output_tokens", usage.completion_tokens)
        latency = round(1000 * (monotonic() - start))
        delay = None
        if error and error.retryable and number < MAX_INVOCATIONS:
            backoff = random.uniform(0.1, 0.25) * 2 ** (number - 1)
            delay = min(max(error.retry_after, backoff), max(0, deadline - monotonic()))
        async with self.scheduler.progress(claim, retry_delay=delay) as db:
            await self.settle(db, invocation, usage, prices, request_id, latency, error)
            if spec.provider not in budgets.FREE_PROVIDERS:
                # A budget alert commits with the usage that reached it.
                await budgets.evaluate(db, claim.tenant)
            if delay is None:
                await close_step(db, row["id"], action.model_dump() if action and not error else None,
                                 error.code if error else None)
                if not error:
                    await checkpoints.save(db, claim, row, "finish" if isinstance(action, Final) else "tool")
        if delay is not None:
            raise RetryScheduled()
        if error:
            raise error
        return action

    @staticmethod
    async def settle(db, invocation, usage: Usage | None, prices, request_id, latency, error):
        status = "reported" if usage else "rejected" if error and error.rejected else "unknown"
        await db.execute(text("""UPDATE usage_records SET status=:status,input_tokens=:prompt,output_tokens=:output,
            estimated_cost=:cost,latency_ms=:latency,provider_request_id=:rid,error_code=:error WHERE id=:id"""),
            {"status": status, "prompt": usage.prompt_tokens if usage else None,
             "output": usage.completion_tokens if usage else None,
             "cost": prices.cost(usage.prompt_tokens, usage.completion_tokens) if prices and usage else None,
             "latency": latency, "rid": request_id, "error": error.code if error else None, "id": invocation})
