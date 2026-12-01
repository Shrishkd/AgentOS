"""Routing: workers choose which published agent handles a request written in plain language.

Someone asks for something without naming an agent. The API records the request as a pending route, and
a worker claims it the way it claims a webhook delivery: one worker at a time, with a claim that expires,
so another worker finishes a route whose worker stopped.

The worker lists the candidates: every agent that takes part in routing and whose newest published
version uses a real model that a healthy worker serves. Mock and built-in agents take structured input,
not requests in words, so they are never chosen. The worker's model reads the request and the
candidates' names, descriptions, instructions and tools, and calls a choose_agent tool once. The worker
then starts an ordinary run of the chosen version with {"request": prompt}. The route, the run and the
run's first events commit together, and the run's submission key names the route, so a request starts at
most one run.

When the worker has no model, the model call fails, or a stopping budget leaves no room for it, matching
words chooses instead, and the route says so. A route makes at most one model call: a worker that takes
over a route whose model call may have been sent matches words.
"""
import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import text

from . import budgets
from .lifecycle import create_run, request_hash
from .providers import Adapter, Final, ModelFailure, Prices, ToolCall, compact
from .runtime import log_error, pause
from .telemetry import execution_span, failed, traceparent

MAX_ATTEMPTS = 3
# A request nobody routed within this time is not started late.
EXPIRY = timedelta(minutes=10)
# The model sees at most this many agents. With more, words pick the likeliest ones first.
MAX_CANDIDATES = 20
NONE = "none of these"
TOOL = "choose_agent"
LANES = 2
IDLE_SECONDS = 1
# A worker without a model leaves a new request this long to workers that can ask one.
DEFER_SECONDS = 5

CLAIM = """UPDATE routes r SET attempts=r.attempts+1,claim_until=clock_timestamp()+make_interval(secs => :lease)
    WHERE r.id=(SELECT id FROM routes WHERE status='pending'
        AND (claim_until IS NULL OR claim_until<=clock_timestamp())
        AND created_at<=clock_timestamp()-make_interval(secs => :defer)
        ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED)
    RETURNING r.id,r.tenant_id,r.submitter_id,r.prompt,r.priority,r.attempts,r.usage_status,
        clock_timestamp()-r.created_at > make_interval(secs => :expiry) AS expired"""
# The newest published version of each agent that takes part, when it uses a real model a healthy worker serves.
CANDIDATES = """SELECT a.id AS agent_id,a.name,a.description,v.id AS version_id,v.number,v.model,v.instructions,
    (v.limits->>'timeout_seconds')::int AS timeout_seconds,
    coalesce((SELECT jsonb_agg(jsonb_build_array(t.name,coalesce(t.definition->>'description','')) ORDER BY t.name)
        FROM version_tools g JOIN tool_registry t ON t.tenant_id=g.tenant_id AND t.id=g.tool_version_id
        WHERE g.agent_version_id=v.id AND t.enabled),'[]'::jsonb) AS tools
    FROM agents a CROSS JOIN LATERAL (SELECT * FROM agent_versions x WHERE x.tenant_id=a.tenant_id
        AND x.agent_id=a.id AND x.state='PUBLISHED' ORDER BY x.number DESC LIMIT 1) v
    WHERE a.tenant_id=:tenant AND a.routable AND v.provider='openai-compatible'
    AND EXISTS (SELECT FROM model_capacity m WHERE m.remote_model=v.model)
    ORDER BY a.name"""
# What a decision writes. Usage columns are written separately, only when a model call was made.
DECIDE = """UPDATE routes SET status=:status,method=:method,agent_id=:agent,agent_version_id=:version,run_id=:run,
    reason=:reason,candidates=CAST(:candidates AS jsonb),failure=:failure,claim_until=NULL,
    decided_at=clock_timestamp() WHERE id=:id"""


@dataclass(frozen=True)
class Candidate:
    agent_id: UUID
    name: str
    description: str
    version_id: UUID
    number: int
    model: str
    instructions: str
    timeout_seconds: int
    tools: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_row(cls, row) -> "Candidate":
        tools = tuple((str(name), str(about)) for name, about in row["tools"])
        return cls(row["agent_id"], row["name"], row["description"], row["version_id"], row["number"],
                   row["model"], row["instructions"], row["timeout_seconds"], tools)

    def summary(self, score: int | None = None) -> dict:
        return {"agent_id": str(self.agent_id), "name": self.name, "version_id": str(self.version_id),
                "version": self.number, "score": score}


@dataclass
class Decision:
    """A chosen candidate, or None with the reason no agent fits."""
    candidate: Candidate | None
    reason: str
    method: str
    scores: dict[UUID, int] = field(default_factory=dict)


# Matching words -------------------------------------------------------------------------------------

STOPWORDS = frozenset("""a about above after again all also am an and any are as at be because been before being
both but by can could did do does doing for from had has have having he her here hers him his how i if in into is
it its just let me more most my no nor not now of off on once only or other our out over own please same she
should so some such than that the their them then there these they this those through to too under until up very
was we were what whats when where which while who whom why will with would you your yours tell show give find get
make need want right using use""".split())
# Everyday words for what common tools do, so a request finds an agent whose tools use other words.
RELATED = (
    ("weather", "forecast", "temperature", "rain", "raining", "snow", "wind", "windy", "sunny", "cloudy", "humid",
     "humidity", "celsius", "fahrenheit", "hot", "cold", "warm", "warmer", "warmest", "storm", "umbrella"),
    ("calculator", "calculate", "calculation", "compute", "math", "arithmetic", "multiply", "divide", "plus",
     "minus", "sum", "percent", "percentage", "equation", "expression"),
    ("time", "clock", "timezone", "date", "today", "hour"),
    ("repository", "repo", "github", "codebase", "wiki"),
    ("length", "count", "characters", "letters", "chars"),
    ("report", "document", "summary", "write"),
)
ARITHMETIC = re.compile(r"\d\s*[-+*/x×÷^%]\s*\d")
WEIGHTS = (("name", 3), ("tool_names", 3), ("description", 2), ("tool_descriptions", 2), ("instructions", 1))


def stem(word: str) -> str:
    for suffix, replacement in (("ies", "y"), ("ing", ""), ("ed", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)] + replacement
    return word


def words(value: str) -> set[str]:
    """Lowercase stems of the meaningful words, without numbers or very short words."""
    found = re.findall(r"[^\W\d_]+", value.lower().replace("_", " "))
    return {stem(w) for w in found if len(w) > 2 and w not in STOPWORDS}


def concepts(prompt: str) -> list[set[str]]:
    """One set per word of the request: the word, and its everyday relatives."""
    groups = [{w} for w in sorted(words(prompt))]
    stems = [{stem(w) for w in group} for group in RELATED]
    for group in groups:
        for related in stems:
            if group & related:
                group |= related
    if ARITHMETIC.search(prompt):
        groups.append(stems[1])
    return groups


def similar(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 5 and (a.startswith(b) or b.startswith(a)))


def fields(c: Candidate) -> dict[str, set[str]]:
    return {"name": words(c.name), "description": words(c.description), "instructions": words(c.instructions),
            "tool_names": words(" ".join(name for name, _ in c.tools)),
            "tool_descriptions": words(" ".join(about for _, about in c.tools))}


def score(c: Candidate, groups: list[set[str]]) -> int:
    """Each word of the request counts once, by the strongest place it appears in the agent."""
    seen = fields(c)
    total = 0
    for group in groups:
        total += max((weight for name, weight in WEIGHTS
                      if any(similar(w, v) for w in group for v in seen[name])), default=0)
    return total


def by_words(prompt: str, candidates: list[Candidate]) -> Decision:
    """The candidate whose name, description, instructions and tools share the most with the request.

    A tie goes to the agent with fewer tools, as the more specialized one, then to the first by name."""
    groups = concepts(prompt)
    scores = {c.agent_id: score(c, groups) for c in candidates}
    ranked = sorted(candidates, key=lambda c: (-scores[c.agent_id], len(c.tools), c.name))
    if not ranked or scores[ranked[0].agent_id] < 2:
        return Decision(None, "No agent's name, description or tools match the request's words.", "keywords", scores)
    best = ranked[0]
    return Decision(best, "Its name, description or tools share the most words with the request.", "keywords", scores)


def shortlist(prompt: str, candidates: list[Candidate], size: int = MAX_CANDIDATES) -> list[Candidate]:
    if len(candidates) <= size:
        return candidates
    groups = concepts(prompt)
    return sorted(candidates, key=lambda c: (-score(c, groups), c.name))[:size]


# Asking the model -----------------------------------------------------------------------------------


def clip(value: str, size: int) -> str:
    value = " ".join(value.split())
    return value if len(value) <= size else value[:size - 1].rstrip() + "…"


def messages(prompt: str, candidates: list[Candidate]) -> tuple[list[dict], list[dict]]:
    """The routing conversation and the choose_agent tool. Long texts are clipped to keep the call small."""
    lines = []
    for c in candidates:
        lines.append("- " + json.dumps(c.name, ensure_ascii=False))
        if c.description.strip():
            lines.append("  Purpose: " + clip(c.description, 400))
        lines.append("  Instructions: " + clip(c.instructions, 300))
        if c.tools:
            lines.append("  Tools: " + "; ".join(name + (": " + clip(about, 120) if about else "")
                                                 for name, about in c.tools[:12]))
    system = ("You route requests on an agent platform. Read the user's request and hand it to the one agent "
              "below that is best able to complete it, judging by each agent's purpose, instructions and tools. "
              f"Call {TOOL} exactly once. Choose {json.dumps(NONE)} when no agent can do what the user asks. "
              "Do not answer the request yourself.\n\nAgents:\n" + "\n".join(lines))
    names = [c.name for c in candidates]
    tool = {"type": "function", "function": {
        "name": TOOL, "description": "Hand the request to one agent, or to none when no agent fits.",
        "parameters": {"type": "object", "properties": {
            "agent": {"type": "string", "enum": names + ([NONE] if NONE not in names else []),
                      "description": "The chosen agent's exact name."},
            "reason": {"type": "string", "description": "One short sentence for the user on why this agent fits."}},
            "required": ["agent", "reason"], "additionalProperties": False}}}
    return [{"role": "system", "content": system}, {"role": "user", "content": prompt}], [tool]


def named(name, candidates: list[Candidate]) -> Candidate | None:
    if not isinstance(name, str):
        return None
    exact = [c for c in candidates if c.name == name.strip()]
    loose = [c for c in candidates if c.name.lower() == name.strip().lower()]
    for matches in (exact, loose):
        if len(matches) == 1:
            return matches[0]
    return None


def interpret(action, candidates: list[Candidate]) -> Decision | None:
    """The model's choice, or None when its reply names no valid choice."""
    agent = reason = None
    if isinstance(action, ToolCall) and action.name == TOOL:
        agent, reason = action.arguments.get("agent"), action.arguments.get("reason")
    elif isinstance(action, Final):
        # Some servers answer in text despite the tool. Accept {"agent": ...} or exactly one agent's name.
        try:
            data = json.loads(action.answer)
            if isinstance(data, dict):
                agent, reason = data.get("agent"), data.get("reason")
        except ValueError:
            mentioned = [c for c in candidates if c.name.lower() in action.answer.lower()]
            if len(mentioned) == 1:
                agent, reason = mentioned[0].name, action.answer
    reason = clip(reason, 300) if isinstance(reason, str) and reason.strip() else None
    if isinstance(agent, str) and agent.strip().lower() == NONE and named(agent, candidates) is None:
        return Decision(None, reason or "No agent can do what the request asks.", "model")
    chosen = named(agent, candidates)
    if chosen is None:
        return None
    return Decision(chosen, reason or "The router chose this agent.", "model")


@dataclass
class Call:
    """One routing model call and what it cost."""
    decision: Decision | None = None
    status: str | None = None  # The usage state: reported, rejected or unknown.
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost: Decimal | None = None
    error: str | None = None


class Router:
    def __init__(self, adapter: Adapter | None, model: str, prices: Prices | None, output_cap: int,
                 timeout: float):
        self.adapter, self.model, self.prices = adapter, model, prices
        self.output_cap, self.timeout = output_cap, timeout

    @property
    def lease(self) -> float:
        # Longer than a model call can take, so a working claim never lapses.
        return self.timeout + 30

    async def ask(self, prompt: str, candidates: list[Candidate], conversation, cap: int) -> Call:
        chat, tools = conversation
        try:
            async with asyncio.timeout(self.timeout + 5):
                reply = await self.adapter.complete(self.model, chat, tools, cap, False)
            usage = reply.usage()
        except TimeoutError:
            return Call(status="unknown", error="provider_timeout")
        except ModelFailure as exc:
            return Call(status="rejected" if exc.rejected else "unknown", error=exc.code)
        call = Call(status="reported", input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens,
                    cost=self.prices.cost(usage.prompt_tokens, usage.completion_tokens) if self.prices else None)
        try:
            call.decision = interpret(reply.action(1), candidates)
            if call.decision is None:
                call.error = "invalid_model_response"
        except ModelFailure as exc:
            call.error = exc.code
        return call

    async def route_one(self, engine) -> bool:
        """Decide one pending route. Returns False when none is waiting."""
        async with engine.begin() as db:
            row = (await db.execute(text(CLAIM), {"lease": self.lease, "expiry": EXPIRY.total_seconds(),
                                                  "defer": 0 if self.adapter is not None else DEFER_SECONDS})
                   ).mappings().one_or_none()
            if row is None:
                return False
            route = dict(row)
            ask_model = self.adapter is not None and route["usage_status"] is None
            # Why the model was not asked, when a worker with a model matched words instead.
            skipped = "model_outcome_unknown" if self.adapter is not None and not ask_model else None
            if route["usage_status"] == "reserved":
                # The previous worker stopped during its model call, which the provider may have charged.
                await db.execute(text("""UPDATE routes SET usage_status='unknown',
                    model_error=coalesce(model_error,'model_outcome_unknown') WHERE id=:id"""), {"id": route["id"]})
            if route["expired"] or route["attempts"] > MAX_ATTEMPTS:
                failure = "expired" if route["expired"] else "routing_attempts_exhausted"
                await db.execute(text(DECIDE), {**empty(route), "status": "failed", "failure": failure})
                return True
            candidates = [Candidate.from_row(r) for r in (await db.execute(
                text(CANDIDATES), {"tenant": route["tenant_id"]})).mappings()]
            if not candidates:
                await db.execute(text(DECIDE), {**empty(route), "status": "failed", "failure": "no_agents"})
                return True
            offered = shortlist(route["prompt"], candidates)
            conversation = messages(route["prompt"], offered)
            cap = self.output_cap
            prompt_size = len(compact(list(conversation)).encode()) + 128
            reserved = self.prices.cost(prompt_size, cap) if self.prices else None
            if ask_model:
                # A stopping budget must have room for the call's worst case, like any model call.
                room = await budgets.allowance(db, route["tenant_id"])
                if room is not None and (reserved is None or reserved > room):
                    ask_model, skipped = False, "workspace_budget_exhausted"
            if ask_model:
                await db.execute(text("""UPDATE routes SET model=:model,usage_status='reserved',reserved_cost=:cost
                    WHERE id=:id"""), {"model": self.model, "cost": reserved, "id": route["id"]})
        call = None
        if ask_model:
            with execution_span("route.model", root=True, route_id=str(route["id"]), model=self.model) as span:
                call = await self.ask(route["prompt"], offered, conversation, cap)
                if call.error:
                    failed(span, call.error)
        if call and call.decision:
            decision = call.decision
        else:
            decision = by_words(route["prompt"], candidates)
            error = (call.error if call else None) or skipped
            if error:
                decision.reason = f"The router model gave no usable choice ({error}), so matching words decided. " \
                    + decision.reason
        await self.decide(engine, route, candidates, decision, call, skipped)
        return True

    async def decide(self, engine, route: dict, candidates: list[Candidate], decision: Decision,
                     call: Call | None, note: str | None) -> None:
        async with engine.begin() as db:
            current = (await db.execute(text("SELECT status,attempts FROM routes WHERE id=:id FOR UPDATE"),
                                        {"id": route["id"]})).mappings().one()
            if current["status"] != "pending" or current["attempts"] != route["attempts"]:
                return  # Another worker took the route over and accounts for this call conservatively.
            if call is not None:
                await db.execute(text("""UPDATE routes SET usage_status=:status,input_tokens=:input,
                    output_tokens=:output,estimated_cost=:cost,model_error=:error WHERE id=:id"""),
                    {"status": call.status, "input": call.input_tokens, "output": call.output_tokens,
                     "cost": call.cost, "error": call.error, "id": route["id"]})
            elif note:
                await db.execute(text("UPDATE routes SET model_error=:error WHERE id=:id"),
                                 {"error": note, "id": route["id"]})
            values = {**empty(route), "method": decision.method, "reason": decision.reason,
                      "candidates": compact([c.summary(decision.scores.get(c.agent_id) if decision.scores else None)
                                             for c in candidates])}
            chosen = decision.candidate
            if chosen is None:
                await db.execute(text(DECIDE), {**values, "status": "unmatched"})
            else:
                values.update(agent=chosen.agent_id, version=chosen.version_id)
                failure, run_id = await start(db, route, chosen)
                if failure:
                    await db.execute(text(DECIDE), {**values, "status": "failed", "failure": failure})
                else:
                    await db.execute(text(DECIDE), {**values, "status": "routed", "run": run_id})
            if call is not None and call.cost is not None:
                # A budget alert commits with the usage that reached it.
                await budgets.evaluate(db, route["tenant_id"])


def empty(route: dict) -> dict:
    return {"id": route["id"], "status": None, "method": None, "agent": None, "version": None, "run": None,
            "reason": None, "candidates": "[]", "failure": None}


def submission_key(route_id: UUID) -> str:
    return f"route:{route_id}"


async def start(db, route: dict, chosen: Candidate) -> tuple[str | None, UUID | None]:
    """Start the chosen version's run, or say why not: (failure, run_id)."""
    tenant = route["tenant_id"]
    version = (await db.execute(text("""SELECT v.id,(v.limits->>'timeout_seconds')::int AS timeout_seconds,
        clock_timestamp() AS now FROM agent_versions v WHERE v.tenant_id=:tenant AND v.id=:version
        AND v.state='PUBLISHED'"""), {"tenant": tenant, "version": chosen.version_id})).mappings().one_or_none()
    if version is None:
        return "version_unavailable", None
    key = submission_key(route["id"])
    existing = await db.scalar(text("SELECT id FROM runs WHERE tenant_id=:tenant AND submission_key=:key"),
                               {"tenant": tenant, "key": key})
    if existing is not None:
        return None, existing
    if await budgets.blocked_until(db, tenant, version["id"]) is not None:
        return "budget_exhausted", None
    # The exclusive admission gate serializes this run with API submissions near the pending limit.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('admission:' || :tenant, 0))"),
                     {"tenant": str(tenant)})
    if await db.scalar(text("SELECT pending_slots(:tenant)"), {"tenant": tenant}) <= 0:
        return "quota_exceeded", None
    run_id = uuid4()
    run_input = {"request": route["prompt"]}
    with execution_span("route.start", root=True, run_id=str(run_id), route_id=str(route["id"])):
        await create_run(db, run_id=run_id, tenant=tenant, version=version["id"], user=route["submitter_id"],
                         key=key, digest=request_hash(version["id"], run_input, route["priority"]),
                         run_input=run_input, priority=route["priority"],
                         deadline=version["now"] + timedelta(seconds=version["timeout_seconds"]),
                         parent=traceparent())
    return None, run_id


async def lane(engine, router: Router, stop: asyncio.Event) -> None:
    """Never ends a worker: a failed route is logged, and its claim lapses so another attempt follows."""
    while not stop.is_set():
        try:
            worked = await router.route_one(engine)
        except Exception as exc:
            log_error("routing_retry", exc)
            worked = False
        if not worked:
            await pause(stop, IDLE_SECONDS)


async def routing_loop(engine, router: Router, stop: asyncio.Event, lanes: int = LANES) -> None:
    await asyncio.gather(*(lane(engine, router, stop) for _ in range(lanes)))
