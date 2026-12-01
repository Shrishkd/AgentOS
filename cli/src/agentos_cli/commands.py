"""The agentos command: ask or run agents, schedule them, follow runs, review approvals, and manage webhooks
and the budget.

Results go to standard output and progress to standard error, so `agentos run ... > answer.txt` keeps
only the answer. Exit codes: 0 the run succeeded or the command worked, 1 the run failed, timed out or
was cancelled, 2 the command was used wrongly, 3 the API refused or could not be reached, 4 --timeout
passed before the run finished.
"""
import argparse
import getpass
import json
import os
import re
import signal
import socket
import sys
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
from time import monotonic, sleep
from uuid import uuid4

from . import __version__, config
from .api import TERMINAL, Api, ApiError
from .listen import Receiver, printer

OK, RUN_FAILED, USAGE, API, STILL_RUNNING = 0, 1, 2, 3, 4
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
EVENTS = ("run.succeeded", "run.failed", "run.cancelled", "run.timed_out", "run.waiting_for_approval",
          "budget.threshold_reached", "budget.limit_reached")


class UsageError(Exception):
    pass


def err(*parts) -> None:
    print(*parts, file=sys.stderr, flush=True)


def emit(value) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def when(value: str | None) -> str:
    if not value:
        return "-"
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%b %d %H:%M:%S")


def table(headers: list[str], rows: list[list], empty: str) -> None:
    if not rows:
        err(empty)
        return
    cells = [[str(c) for c in row] for row in [headers, *rows]]
    widths = [max(len(row[i]) for row in cells) for i in range(len(headers))]
    for row in cells:
        print("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip())


def expires(expiry: datetime) -> str:
    """The local time a token expires, with the date when that is not today, as for an eight-hour token."""
    local = expiry.astimezone()
    return f"{local:%H:%M}" if local.date() == datetime.now().astimezone().date() else f"{local:%b %d %H:%M}"


def client(args) -> Api:
    profile = config.load(args.url, args.tenant)
    if not profile.tenant or not profile.token:
        raise UsageError("Not logged in. Run: agentos login --tenant TENANT_ID (or set AGENTOS_TENANT and AGENTOS_TOKEN).")
    return Api(profile.url, profile.tenant, profile.token)


# Login ---------------------------------------------------------------------------------------------


def login(args) -> int:
    saved = config.load(args.url, args.tenant)
    tenant = args.tenant or saved.tenant
    if not tenant or not UUID.match(tenant):
        raise UsageError("Give the workspace's tenant ID with --tenant. python scripts/demo.py token prints one.")
    if args.token_stdin:
        token = sys.stdin.read().strip()
    elif os.environ.get("AGENTOS_TOKEN"):
        token = os.environ["AGENTOS_TOKEN"]
    else:
        token = getpass.getpass("Access token: ").strip()
    if not token:
        raise UsageError("No access token was given.")
    api = Api(saved.url, tenant, token)
    workspace = api.get("/workspace")
    path = config.save(config.Profile(saved.url, tenant, token))
    expiry = config.token_expiry(token)
    err(f"Logged in to {workspace['slug']} as {workspace['role']} at {saved.url}. Saved to {path}.")
    if expiry:
        err(f"The token expires at {expires(expiry)}. Log in again with a new token after that.")
    return OK


def logout(args) -> int:
    err("Removed the saved login." if config.forget() else "No saved login.")
    return OK


def whoami(args) -> int:
    api = client(args)
    workspace = api.get("/workspace")
    if args.json:
        emit({**workspace, "url": api.url, "tenant": api.tenant})
        return OK
    expiry = config.token_expiry(api.token)
    print(f"Workspace   {workspace['slug']} ({api.tenant})")
    print(f"Role        {workspace['role']}")
    print(f"API         {api.url}")
    print(f"Limits      {workspace['concurrency_limit']} concurrent, {workspace['pending_limit']} pending, "
          f"{workspace['submissions_per_minute']} submissions a minute")
    if expiry:
        left = (expiry - datetime.now(UTC)).total_seconds()
        print(f"Token       {'expires' if left > 0 else 'expired'} at {expires(expiry)}")
    return OK


# Agents and runs -----------------------------------------------------------------------------------


def published(api: Api, agent: dict) -> dict | None:
    versions = [v for v in api.pages(f"/agents/{agent['id']}/versions") if v["state"] == "PUBLISHED"]
    return max(versions, key=lambda v: v["number"], default=None)


def agents(args) -> int:
    api = client(args)
    rows = [(agent, published(api, agent)) for agent in api.pages("/agents")]
    if args.json:
        emit([{**agent, "published_version": version} for agent, version in rows])
        return OK
    table(["AGENT", "PUBLISHED", "MODEL", "ROUTING", "ID"],
          [[agent["name"], f"v{v['number']}" if v else "-", f"{v['provider']}/{v['model']}" if v else "-",
            "on" if agent.get("routable", True) else "off", agent["id"]]
           for agent, v in rows], "No agents yet. Create one in the dashboard.")
    return OK


def find_agent(api: Api, reference: str) -> dict | None:
    if UUID.match(reference):
        try:
            return api.get(f"/agents/{reference}")
        except ApiError as error:
            if error.status == 404:
                return None
            raise
    everything = list(api.pages("/agents"))
    exact = [a for a in everything if a["name"] == reference]
    loose = [a for a in everything if a["name"].lower() == reference.lower()]
    for matches in (exact, loose):
        if len(matches) == 1:
            return matches[0]
    near = [a["name"] for a in everything if reference.lower() in a["name"].lower()]
    raise UsageError(f"No agent is named {reference!r}." + (f" Did you mean: {', '.join(near[:5])}?" if near else
                                                            " List them with: agentos agents"))


def run_input(args) -> dict:
    given = [value for value in (args.text, args.input, args.input_file) if value is not None]
    if len(given) != 1:
        raise UsageError("Give the run's input with exactly one of --text, --input or --input-file.")
    if args.text is not None:
        return {"text": args.text}
    try:
        if args.input is not None:
            value = json.loads(args.input)
        elif args.input_file == "-":
            value = json.load(sys.stdin)
        else:
            with open(args.input_file, encoding="utf-8") as file:
                value = json.load(file)
    except (OSError, ValueError) as error:
        raise UsageError(f"The input is not readable JSON: {error}") from None
    if not isinstance(value, dict):
        raise UsageError("The input must be a JSON object, such as {\"text\": \"Hello\"}.")
    return value


def waiting_note(api: Api, run_id: str) -> None:
    pending = [a for a in api.pages("/approvals", status="pending") if a["run_id"] == run_id]
    for approval in pending:
        err(f"  {approval['tool_name']} needs review. Approve with: agentos approve {approval['id']}")


def follow(api: Api, run: dict, timeout: float | None) -> dict:
    """Report state changes on standard error until the run ends, then return it.

    The API ends the event stream once the run has ended. A stream cut earlier, for example by a proxy,
    is resumed after the last event seen.
    """
    deadline = None if timeout is None else monotonic() + timeout
    # Events up to the run's current revision are already known, so only later changes are reported.
    last, position = run["status"], run.get("revision", 0)
    while last not in TERMINAL:
        for event in api.events(run["id"], after=position, deadline=deadline):
            position = event["seq"]
            if event["kind"] != "run.state":
                continue
            status = event["payload"]["status"]
            if status != last:
                err(f"  {status.lower().replace('_', ' ')}")
                last = status
                if status == "WAITING_FOR_APPROVAL":
                    waiting_note(api, run["id"])
                elif status == "PAUSED":
                    err(f"  Resume with: agentos resume {run['id']}")
            if status in TERMINAL:
                break
        else:
            last = api.get(f"/runs/{run['id']}")["status"]
            if last not in TERMINAL:
                if deadline is not None and monotonic() >= deadline:
                    raise TimeoutError("The run did not finish in time.")
                sleep(1)
    return api.get(f"/runs/{run['id']}")


def finish(run: dict, as_json: bool) -> int:
    if as_json:
        emit(run)
    if run["status"] == "SUCCEEDED":
        if not as_json:
            output = run.get("output")
            if isinstance(output, dict) and set(output) == {"answer"} and isinstance(output["answer"], str):
                print(output["answer"])
            else:
                emit(output)
        return OK
    reason = f": {run['failure_reason']}" if run.get("failure_reason") else ""
    err(f"Run {run['id']} ended {run['status'].lower().replace('_', ' ')}{reason}")
    return RUN_FAILED


def run(args) -> int:
    api = client(args)
    body = run_input(args)
    agent = find_agent(api, args.agent)
    if agent is None:
        # Not an agent ID, so the API checks it as a version ID.
        version_id, label = args.agent, "version " + args.agent[:8]
    elif args.agent_version:
        version = api.get(f"/agents/{agent['id']}/versions/{args.agent_version}")
        version_id, label = version["id"], f"{agent['name']} v{version['number']}"
    else:
        version = published(api, agent)
        if version is None:
            raise UsageError(f"{agent['name']} has no published version. Publish one in the dashboard.")
        version_id, label = version["id"], f"{agent['name']} v{version['number']}"
    submitted = api.submit(version_id, body, args.priority, args.key)
    err(f"Run {submitted['id']} {submitted['status'].lower()} for {label}.")
    if args.no_wait:
        if args.json:
            emit(submitted)
        else:
            print(submitted["id"])
        return OK
    try:
        return finish(follow(api, submitted, args.timeout), args.json)
    except TimeoutError:
        err(f"Still running after {args.timeout:g} s. Follow it with: agentos watch {submitted['id']}")
        return STILL_RUNNING


# Requests in plain language --------------------------------------------------------------------------


def decided(api: Api, route: dict, deadline: float | None) -> dict:
    """Wait until a worker has chosen the request's agent, or decided that none fits."""
    started, noted = monotonic(), False
    while route["status"] == "pending":
        if deadline is not None and monotonic() >= deadline:
            raise TimeoutError("No agent was chosen in time.")
        if not noted and monotonic() - started > 10:
            err("  No worker has routed the request yet. Check that a worker is running.")
            noted = True
        sleep(1)
        route = api.get(f"/routes/{route['id']}")
    return route


def ask(args) -> int:
    """Ask in plain language. The router chooses the agent; its run is then followed like agentos run."""
    api = client(args)
    prompt = " ".join(args.prompt).strip()
    if prompt == "-":
        prompt = sys.stdin.read().strip()
    if not prompt:
        raise UsageError("Say what you need, as in: agentos ask \"What's the weather in Tokyo right now?\"")
    deadline = None if args.timeout is None else monotonic() + args.timeout
    route = api.post("/routes", {"prompt": prompt, "priority": args.priority}, key=args.key or str(uuid4()))
    err(f"Request {route['id'][:8]} sent. Choosing an agent...")
    try:
        route = decided(api, route, deadline)
    except TimeoutError:
        err(f"No agent was chosen within {args.timeout:g} s. The request is still waiting for a worker.")
        return STILL_RUNNING
    if route["status"] != "routed":
        if args.json:
            emit({"route": route, "run": None})
        reason = route["reason"] or route["failure"] or route["status"]
        err(("No agent fits the request: " if route["status"] == "unmatched" else "No run started: ") + reason)
        return RUN_FAILED
    how = f"the model {route['model']}" if route["method"] == "model" else "matching words"
    err(f"Routed to {route['agent_name']} v{route['agent_version_number']} by {how}: {route['reason']}")
    current = api.get(f"/runs/{route['run_id']}")
    if args.no_wait:
        if args.json:
            emit({"route": route, "run": current})
        else:
            print(current["id"])
        return OK
    try:
        remaining = None if deadline is None else max(0.0, deadline - monotonic())
        final = follow(api, current, remaining)
    except TimeoutError:
        err(f"Still running after {args.timeout:g} s. Follow it with: agentos watch {current['id']}")
        return STILL_RUNNING
    if args.json:
        emit({"route": route, "run": final})
        return OK if final["status"] == "SUCCEEDED" else RUN_FAILED
    return finish(final, False)


def find_run(api: Api, reference: str) -> dict:
    if UUID.match(reference):
        return api.get(f"/runs/{reference}")
    if not re.fullmatch(r"[0-9a-fA-F-]{4,36}", reference):
        raise UsageError("Give a run ID or at least its first four characters.")
    matches = [r for r in api.pages("/runs", limit=100, search=reference) if r["id"].startswith(reference.lower())]
    if len(matches) != 1:
        raise UsageError(f"{len(matches)} runs start with {reference}. Give more of the ID.")
    return matches[0]


def watch(args) -> int:
    api = client(args)
    current = find_run(api, args.run)
    err(f"Run {current['id']} is {current['status'].lower().replace('_', ' ')}.")
    if current["status"] == "WAITING_FOR_APPROVAL":
        waiting_note(api, current["id"])
    try:
        return finish(follow(api, current, args.timeout), args.json)
    except TimeoutError:
        err(f"Still running after {args.timeout:g} s.")
        return STILL_RUNNING


def duration(run: dict) -> str:
    if run["status"] not in TERMINAL:
        return "-"
    start, end = (datetime.fromisoformat(run[k].replace("Z", "+00:00")) for k in ("created_at", "updated_at"))
    seconds = (end - start).total_seconds()
    return f"{seconds:.1f} s" if seconds < 60 else f"{seconds / 60:.1f} min"


def runs(args) -> int:
    api = client(args)
    query = {"status": args.status.upper() if args.status else None, "search": args.search}
    if args.agent:
        agent = find_agent(api, args.agent)
        if agent is None:
            raise UsageError(f"No agent has the ID {args.agent}.")
        query["agent_id"] = agent["id"]
    items = list(api.pages("/runs", limit=args.limit, **query))
    if args.json:
        emit(items)
        return OK
    table(["RUN", "AGENT", "STATUS", "STARTED", "DURATION", "FAILURE"],
          [[r["id"][:8], r.get("agent_name") or "-", r["status"], when(r["created_at"]), duration(r),
            r.get("failure_reason") or ""] for r in items], "No runs match.")
    return OK


def show(args) -> int:
    api = client(args)
    current = find_run(api, args.run)
    steps = api.get(f"/runs/{current['id']}/steps") if args.steps else None
    if args.json:
        emit({**current, **({"steps": steps} if steps is not None else {})})
        return OK
    print(f"Run         {current['id']}")
    print(f"Agent       {current.get('agent_name') or '-'} (version {current['agent_version_id'][:8]})")
    print(f"Status      {current['status']}" + (f" ({current['failure_reason']})" if current.get("failure_reason") else ""))
    print(f"Started     {when(current['created_at'])}, updated {when(current['updated_at'])}")
    print(f"Input       {json.dumps(current['input'], ensure_ascii=False)}")
    if current.get("output") is not None:
        print(f"Output      {json.dumps(current['output'], ensure_ascii=False)}")
    for step in steps or []:
        result = step.get("error_code") or json.dumps(step.get("result"), ensure_ascii=False)
        label = step.get("tool_name") or step["kind"]
        print(f"  step {step['ordinal']}  {label:<20} {step['status']:<9} {result[:100]}")
    return OK


def cancel(args) -> int:
    api = client(args)
    current = find_run(api, args.run)
    result = api.post(f"/runs/{current['id']}/cancel")
    err(f"Run {result['id']} is {result['status'].lower().replace('_', ' ')}.")
    return OK


def pause(args) -> int:
    api = client(args)
    current = find_run(api, args.run)
    result = api.post(f"/runs/{current['id']}/pause")
    if result["status"] == "PAUSE_REQUESTED":
        err(f"Run {result['id']} pauses after its current step. Resume with: agentos resume {result['id'][:8]}")
    else:
        err(f"Run {result['id']} is paused. Resume with: agentos resume {result['id'][:8]}")
    return OK


def resume(args) -> int:
    api = client(args)
    current = find_run(api, args.run)
    result = api.post(f"/runs/{current['id']}/resume")
    err(f"Run {result['id']} is {result['status'].lower().replace('_', ' ')}. Follow it with: agentos watch "
        f"{result['id'][:8]}")
    return OK


# Approvals -----------------------------------------------------------------------------------------


def find_approval(api: Api, reference: str) -> dict:
    if UUID.match(reference):
        return api.get(f"/approvals/{reference}")
    matches = [a for a in api.pages("/approvals", status="pending") if a["id"].startswith(reference.lower())]
    if len(matches) != 1:
        raise UsageError(f"{len(matches)} pending approvals start with {reference}. Give more of the ID.")
    return matches[0]


def approvals(args) -> int:
    api = client(args)
    items = list(api.pages("/approvals", limit=args.limit, status=None if args.all else "pending"))
    if args.json:
        emit(items)
        return OK
    table(["APPROVAL", "RUN", "TOOL", "RISK", "STATUS", "EXPIRES", "ARGUMENTS"],
          [[a["id"][:8], a["run_id"][:8], a["tool_name"], a["risk"], a["status"], when(a["expires_at"]),
            json.dumps(a["arguments"], ensure_ascii=False)[:60]] for a in items],
          "No approvals are waiting." if not args.all else "No approvals yet.")
    return OK


def decide(args, decision: str) -> int:
    api = client(args)
    proposal = find_approval(api, args.approval)
    body = {"decision": decision, "action_digest": proposal["action_digest"], "reason": args.reason}
    result = api.post(f"/approvals/{proposal['id']}/decision", body)
    err(f"{result['tool_name']} {result['status']} for run {result['run_id'][:8]}, "
        f"with arguments {json.dumps(result['arguments'], ensure_ascii=False)}.")
    return OK


# Webhooks ------------------------------------------------------------------------------------------


def find_webhook(api: Api, reference: str) -> dict:
    if UUID.match(reference):
        return api.get(f"/webhooks/{reference}")
    matches = [w for w in api.pages("/webhooks") if w["id"].startswith(reference.lower())]
    if len(matches) != 1:
        raise UsageError(f"{len(matches)} webhooks start with {reference}. Give more of the ID.")
    return matches[0]


def show_secret(secret: str) -> None:
    print(secret)
    err("This signing secret is shown once. Give it to the receiver to verify deliveries.")


def webhooks(args) -> int:
    api = client(args)
    action = args.webhook_command
    if action == "list":
        items = list(api.pages("/webhooks"))
        if args.json:
            emit(items)
            return OK
        table(["WEBHOOK", "STATE", "EVENTS", "LAST DELIVERY", "URL"],
              [[w["id"][:8], "active" if w["enabled"] else (w["disabled_reason"] or "paused"),
                ",".join(e.removeprefix("run.") for e in w["events"]),
                f"{w['last_delivery']['status']} {when(w['last_delivery']['created_at'])}" if w["last_delivery"] else "-",
                w["url"]] for w in items], "No webhooks yet. Add one with: agentos webhooks add URL")
    elif action == "add":
        created = api.post("/webhooks", {"url": args.endpoint, "events": args.event or list(EVENTS[:2]),
                                         "description": args.description, "include_output": args.include_output})
        err(f"Added webhook {created['id']} for {', '.join(created['events'])}.")
        show_secret(created["secret"])
    elif action == "rotate":
        hook = find_webhook(api, args.webhook)
        rotated = api.post(f"/webhooks/{hook['id']}/rotate-secret", {"keep_previous": not args.now})
        if not args.now:
            err(f"The previous secret keeps signing until {when(rotated['previous_secret_expires_at'])}.")
        show_secret(rotated["secret"])
    elif action == "test":
        hook = find_webhook(api, args.webhook)
        sent = api.post(f"/webhooks/{hook['id']}/test")
        err(f"Queued test delivery {sent['id']}. See it with: agentos webhooks deliveries {hook['id'][:8]}")
    elif action == "deliveries":
        hook = find_webhook(api, args.webhook)
        items = list(api.pages(f"/webhooks/{hook['id']}/deliveries", limit=args.limit))
        if args.json:
            emit(items)
            return OK
        table(["DELIVERY", "EVENT", "RUN", "STATUS", "ATTEMPTS", "ANSWER", "SENT"],
              [[d["id"][:8], d["event"], (d["run_id"] or "-")[:8], d["status"], d["attempts"],
                d["response_status"] or d["error"] or "-", when(d["created_at"])] for d in items],
              "No deliveries yet.")
    elif action == "remove":
        hook = find_webhook(api, args.webhook)
        api.call("DELETE", f"/webhooks/{hook['id']}")
        err(f"Removed webhook {hook['id']}.")
    return OK


# Schedules ------------------------------------------------------------------------------------------

REASONS = {"overlap": "the previous run was still active", "version_unavailable": "no published version to run",
           "budget_exhausted": "the monthly budget was used up", "quota_exceeded": "the pending run limit was reached"}


def find_schedule(api: Api, reference: str) -> dict:
    if UUID.match(reference):
        return api.get(f"/schedules/{reference}")
    everything = list(api.pages("/schedules"))
    matches = [s for s in everything if s["name"].lower() == reference.lower()] or \
        [s for s in everything if s["id"].startswith(reference.lower())]
    if len(matches) != 1:
        raise UsageError(f"{len(matches)} schedules match {reference!r}. Give its name or more of its ID.")
    return matches[0]


def fire_text(fire: dict | None) -> str:
    if not fire:
        return "not run yet"
    if fire["outcome"] == "started":
        return f"started {fire['run_id'][:8]} ({(fire.get('run_status') or '-').lower()})"
    if fire["outcome"] == "missed":
        return "missed"
    return f"skipped: {REASONS.get(fire['reason'], fire['reason'])}"


def schedule_input(args) -> dict:
    if args.text is None and args.input is None and args.input_file is None:
        return {}
    return run_input(args)


def show_schedule(schedule: dict) -> None:
    version = f"version {schedule['agent_version_number']}" if schedule["agent_version_id"] else "newest published"
    print(f"Schedule    {schedule['name']} ({schedule['id']})")
    print(f"When        {schedule['description']}, {schedule['timezone']}  [{schedule['cron']}]")
    print(f"Agent       {schedule['agent_name']}, {version}")
    print(f"Input       {json.dumps(schedule['input'], ensure_ascii=False)}")
    print(f"Overlap     {'allowed' if schedule['overlap'] == 'allow' else 'skip a time while a run is active'}")
    print(f"Next run    {when(schedule['next_run_at']) if schedule['next_run_at'] else 'paused'}")
    print(f"Last time   {fire_text(schedule['last_fire'])}")


def schedules(args) -> int:
    api = client(args)
    action = args.schedule_command
    if action == "list":
        items = list(api.pages("/schedules"))
        if args.json:
            emit(items)
            return OK
        table(["SCHEDULE", "WHEN", "ZONE", "NEXT RUN", "LAST TIME", "ID"],
              [[s["name"], s["description"], s["timezone"], when(s["next_run_at"]) if s["next_run_at"] else "paused",
                fire_text(s["last_fire"]), s["id"][:8]] for s in items],
              "No schedules yet. Add one with: agentos schedules add NAME --agent AGENT --cron EXPR")
        return OK
    if action == "preview":
        query = f"/schedules/preview?cron={quote(args.cron)}&timezone={quote(args.tz)}"
        preview = api.get(query)
        if args.json:
            emit(preview)
            return OK
        print(f"{preview['description']} ({preview['timezone']})")
        for moment in preview["next_runs"]:
            print(f"  {when(moment)}")
        return OK
    if action == "add":
        agent = find_agent(api, args.agent)
        if agent is None:
            raise UsageError(f"No agent has the ID {args.agent}.")
        body = {"name": args.name, "agent_id": agent["id"], "cron": args.cron, "timezone": args.tz,
                "input": schedule_input(args), "overlap": "allow" if args.allow_overlap else "skip",
                "enabled": not args.paused}
        if args.agent_version:
            body["agent_version_id"] = args.agent_version
        created = api.post("/schedules", body)
        err(f"Added schedule {created['id']}.")
        result = created
    else:
        schedule = find_schedule(api, args.schedule)
        path = f"/schedules/{schedule['id']}"
        if action == "show":
            result = schedule
            if not args.json:
                show_schedule(schedule)
                for fire in api.get(path + "/fires", limit=args.limit)["items"]:
                    print(f"  {when(fire['scheduled_for'])}  {'run now  ' if fire['manual'] else ''}{fire_text(fire)}")
                return OK
        elif action in ("pause", "resume"):
            result = api.call("PATCH", path, {"enabled": action == "resume"})
            err(f"Schedule {result['name']} is {'active' if result['enabled'] else 'paused'}.")
        elif action == "run":
            run = api.post(path + "/run")
            err(f"Started run {run['id']} from {schedule['name']}. Follow it with: agentos watch {run['id'][:8]}")
            print(run["id"])
            return OK
        else:
            api.call("DELETE", path)
            err(f"Removed schedule {schedule['name']}. Its runs remain.")
            return OK
    if args.json:
        emit(result)
    else:
        show_schedule(result)
    return OK


# Budget --------------------------------------------------------------------------------------------


def usd(value) -> str:
    """A dollar amount: cents from a dollar up, every significant digit below a dollar, never an exponent."""
    amount = Decimal(str(value))
    if amount >= 1 or amount == 0:
        return f"${amount:,.2f}"
    return "$" + format(amount.normalize(), "f")


def meter(spent: Decimal, limit: Decimal, width: int = 24) -> str:
    filled = min(width, int(width * spent / limit)) if limit else 0
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def show_budget(status: dict) -> None:
    budget = status["budget"]
    month = datetime.fromisoformat(status["period_start"].replace("Z", "+00:00")).strftime("%B %Y")
    resets = datetime.fromisoformat(status["period_end"].replace("Z", "+00:00")).strftime("%b %d")
    spent = Decimal(status["spent_usd"])
    print(f"Month       {month} (UTC), resets {resets} 00:00 UTC")
    if not budget:
        print(f"Spent       {usd(spent)}")
        print("Budget      none. Set one with: agentos budget set LIMIT")
        return
    limit = Decimal(budget["monthly_limit_usd"])
    share = int(100 * spent / limit)
    print(f"Spent       {usd(spent)} of {usd(limit)} ({share}%)  {meter(spent, limit)}")
    print(f"Remaining   {usd(status['remaining_usd'])}")
    print(f"Alerts at   {', '.join([f'{p}%' for p in budget['alert_thresholds']] + ['the limit'])}")
    stop = budget["enforcement"] == "block"
    print(f"At limit    {'alert and stop real-model spending' if stop else 'alert only'}")
    if Decimal(status["unconfirmed_usd"]):
        print(f"Unconfirmed {usd(status['unconfirmed_usd'])} from calls whose outcome is unknown")
    if status["unpriced_calls"]:
        print(f"Unpriced    {status['unpriced_calls']} calls to a model without prices")
    for alert in status["alerts"]:
        what = "limit reached" if alert["threshold_percent"] == 100 else f"{alert['threshold_percent']}% reached"
        print(f"  {when(alert['created_at'])}  {what}: {usd(alert['spent_usd'])} of {usd(alert['limit_usd'])}")
    if status["blocking"]:
        err("The limit is reached: runs of real models are refused until the budget resets or the limit is raised.")


def budget(args) -> int:
    api = client(args)
    action = args.budget_command or "show"
    if action == "remove":
        try:
            api.call("DELETE", "/budget")
        except ApiError as error:
            if error.status != 404:
                raise
            err("No budget is set.")
            return OK
        err("Removed the budget. Nothing is refused and no alerts are sent.")
        return OK
    if action == "set":
        try:
            limit = Decimal(args.limit)
        except InvalidOperation:
            raise UsageError(f"{args.limit!r} is not an amount in dollars, such as 50 or 12.50.") from None
        current = api.get("/budget")["budget"] or {}
        thresholds = [] if args.no_alerts else args.alert or current.get("alert_thresholds", [80])
        enforcement = args.enforcement or current.get("enforcement", "notify")
        status = api.call("PUT", "/budget", {"monthly_limit_usd": format(limit, "f"),
                                             "alert_thresholds": thresholds, "enforcement": enforcement})
    else:
        status = api.get("/budget")
    if args.json:
        emit(status)
    else:
        show_budget(status)
    return OK


def listen(args) -> int:
    """Receive webhooks here through a temporary webhook that is removed on exit."""
    api = client(args)
    endpoint = args.forward_url or f"http://host.docker.internal:{args.port}/"
    description = f"agentos listen on {socket.gethostname()}"[:200]
    try:
        server = Receiver((args.bind, args.port), "", printer(args.json, sys.stdout, sys.stderr))
    except OSError as error:
        raise UsageError(f"Cannot listen on {args.bind}:{args.port}: {error}. Choose another --port.") from None
    try:
        hook = api.post("/webhooks", {"url": endpoint, "events": args.event or list(EVENTS),
                                      "description": description,
                                      "include_output": args.include_output})
    except ApiError:
        server.server_close()
        raise
    server.secret = hook["secret"]
    # A listener closed without stopping, for example with its terminal window, leaves its temporary webhook
    # behind. This listener now holds the address, so a webhook with that address and description is a leftover.
    for leftover in api.pages("/webhooks"):
        if leftover["id"] != hook["id"] and leftover["url"] == endpoint and leftover["description"] == description:
            try:
                api.call("DELETE", f"/webhooks/{leftover['id']}")
                err(f"Removed webhook {leftover['id'][:8]}, left behind by an earlier listener on this address.")
            except ApiError:
                pass

    def stop(*_):
        raise KeyboardInterrupt

    # Stop signals also remove the temporary webhook: a closed terminal (SIGHUP), a service manager
    # (SIGTERM) or Ctrl+Break on Windows (SIGBREAK).
    for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    err(f"Listening on {args.bind}:{args.port}. AgentOS delivers to {endpoint} through temporary webhook "
        f"{hook['id'][:8]}. Press Ctrl+C to stop.")
    try:
        if not args.no_test:
            api.post(f"/webhooks/{hook['id']}/test")
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if args.keep:
            err(f"Kept webhook {hook['id']}. Its secret is {hook['secret']}")
        else:
            try:
                api.call("DELETE", f"/webhooks/{hook['id']}")
                err("Removed the temporary webhook.")
            except ApiError as error:
                err(f"Could not remove webhook {hook['id']}: {error.message} Remove it with: agentos webhooks remove "
                    f"{hook['id']}")
    return OK


# Parser ----------------------------------------------------------------------------------------------


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="agentos", description="Run AgentOS agents and follow their work from a terminal.",
                                   epilog="Exit codes: 0 done, 1 run failed, 2 usage, 3 API error, 4 still running.")
    root.add_argument("--version", action="version", version=f"agentos {__version__}")
    root.add_argument("--url", help=f"AgentOS address, default from login or {config.DEFAULT_URL}")
    root.add_argument("--tenant", help="tenant ID, default from login or AGENTOS_TENANT")
    commands = root.add_subparsers(title="commands", metavar="COMMAND")
    # The same options after a command, as in `agentos login --tenant ID`. Absent, they leave the root's value.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--url", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--tenant", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    listing = argparse.ArgumentParser(add_help=False, parents=[common])
    listing.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print JSON instead of text")

    def command(name, handler, help_text, json_flag=True, **kw):
        sub = commands.add_parser(name, help=help_text, description=help_text, parents=[common], **kw)
        sub.set_defaults(handler=handler)
        if json_flag:
            sub.add_argument("--json", action="store_true", help="print JSON instead of text")
        return sub

    sub = command("login", login, "Save the API address, tenant and access token for later commands.", False)
    sub.add_argument("--token-stdin", action="store_true", help="read the token from standard input")
    command("logout", logout, "Remove the saved login.", False)
    command("whoami", whoami, "Show the workspace, your role and when your token expires.")
    command("agents", agents, "List agents and their newest published versions.")

    sub = command("run", run, "Run an agent's newest published version and wait for its answer.")
    sub.add_argument("agent", help="agent name or ID, or an agent version ID")
    given = sub.add_argument_group("input (choose one)")
    given.add_argument("--text", help='send {"text": TEXT} as the input')
    given.add_argument("--input", help="send this JSON object as the input")
    given.add_argument("--input-file", metavar="PATH", help="send the JSON object in this file, or - for standard input")
    sub.add_argument("--agent-version", metavar="ID", help="run this version ID instead of the newest published one")
    sub.add_argument("--priority", type=int, default=0, choices=range(10), metavar="0-9")
    sub.add_argument("--key", help="idempotency key: repeating a submission with the same key returns the same run")
    sub.add_argument("--no-wait", action="store_true", help="print the run ID and return at once")
    sub.add_argument("--timeout", type=float, help="stop waiting after this many seconds (exit 4)")

    sub = command("ask", ask, "Ask in plain language. The router chooses the agent, then the answer is printed.")
    sub.add_argument("prompt", nargs="+", help="what you need, such as \"What's the weather in Tokyo?\", or - for "
                     "standard input")
    sub.add_argument("--priority", type=int, default=0, choices=range(10), metavar="0-9")
    sub.add_argument("--key", help="idempotency key: repeating a request with the same key returns the same one")
    sub.add_argument("--no-wait", action="store_true", help="print the run ID once an agent is chosen, and return")
    sub.add_argument("--timeout", type=float, help="stop waiting after this many seconds (exit 4)")

    sub = command("watch", watch, "Follow a run until it ends, then print its answer.")
    sub.add_argument("run", help="run ID or its first characters")
    sub.add_argument("--timeout", type=float, help="stop waiting after this many seconds (exit 4)")

    sub = command("runs", runs, "List recent runs, newest first.")
    sub.add_argument("--status", choices=["queued", "running", "waiting_for_approval", "retry_wait", "paused",
                                          "pause_requested", "succeeded", "failed", "timed_out", "cancelled",
                                          "cancel_requested", "created"])
    sub.add_argument("--agent", help="only this agent's runs, by name or ID")
    sub.add_argument("--search", help="run ID prefix or part of an agent name")
    sub.add_argument("--limit", type=int, default=20)

    sub = command("show", show, "Show one run's input, state and output.")
    sub.add_argument("run", help="run ID or its first characters")
    sub.add_argument("--steps", action="store_true", help="also list the run's model and tool steps")

    sub = command("cancel", cancel, "Cancel a run.", False)
    sub.add_argument("run", help="run ID or its first characters")
    sub = command("pause", pause, "Pause a run. A running one pauses after its current step.", False)
    sub.add_argument("run", help="run ID or its first characters")
    sub = command("resume", resume, "Resume a paused run from its last checkpoint.", False)
    sub.add_argument("run", help="run ID or its first characters")

    sub = command("approvals", approvals, "List tool calls waiting for review.")
    sub.add_argument("--all", action="store_true", help="include decided and expired approvals")
    sub.add_argument("--limit", type=int, default=50)
    for name, decision in (("approve", "approve"), ("reject", "reject")):
        sub = command(name, lambda args, d=decision: decide(args, d), f"{name.capitalize()} a tool call waiting for review.",
                      False)
        sub.add_argument("approval", help="approval ID or its first characters")
        sub.add_argument("--reason", help="a note kept with the decision")

    hooks = command("webhooks", webhooks, "Manage webhooks (tenant administrators).")
    actions = hooks.add_subparsers(dest="webhook_command", metavar="ACTION", required=True)
    actions.add_parser("list", help="list webhooks and their last delivery", parents=[listing])
    add = actions.add_parser("add", help="add a webhook and print its signing secret once", parents=[common])
    add.add_argument("endpoint", metavar="URL")
    add.add_argument("--event", action="append", choices=EVENTS, help="repeat for each event; default succeeded and failed")
    add.add_argument("--description", default="")
    add.add_argument("--include-output", action="store_true", help="include run output in run.succeeded events")
    for name, text in (("test", "send a webhook.test event"), ("remove", "delete a webhook and its delivery history"),
                       ("deliveries", "list recent deliveries"), ("rotate", "issue a new signing secret")):
        action = actions.add_parser(name, help=text, parents=[listing if name == "deliveries" else common])
        action.add_argument("webhook", help="webhook ID or its first characters")
        if name == "deliveries":
            action.add_argument("--limit", type=int, default=20)
        if name == "rotate":
            action.add_argument("--now", action="store_true", help="stop signing with the previous secret at once")

    plans = command("schedules", schedules, "Run agents on a schedule: list, add, show, pause, resume, run or remove.")
    actions = plans.add_subparsers(dest="schedule_command", metavar="ACTION", required=True)
    actions.add_parser("list", help="list schedules with their next and last times", parents=[listing])
    preview = actions.add_parser("preview", help="describe a cron expression and its next times", parents=[listing])
    preview.add_argument("cron", help='five fields, such as "0 9 * * 1-5"')
    preview.add_argument("--tz", default="UTC", help="IANA time zone, such as Asia/Kolkata (default UTC)")
    add = actions.add_parser("add", help="add a schedule for an agent", parents=[listing])
    add.add_argument("name")
    add.add_argument("--agent", required=True, help="agent name or ID")
    add.add_argument("--cron", required=True, help='five fields, such as "0 9 * * 1-5" for weekdays at 09:00')
    add.add_argument("--tz", default="UTC", help="IANA time zone, such as Asia/Kolkata (default UTC)")
    add.add_argument("--agent-version", metavar="ID", help="pin this version instead of following the newest one")
    add.add_argument("--allow-overlap", action="store_true", help="start a run even while the previous one is active")
    add.add_argument("--paused", action="store_true", help="add it paused")
    given = add.add_argument_group("input (choose one, default {})")
    given.add_argument("--text", help='send {"text": TEXT} as the input')
    given.add_argument("--input", help="send this JSON object as the input")
    given.add_argument("--input-file", metavar="PATH", help="send the JSON object in this file, or - for standard input")
    for name, text in (("show", "show a schedule and what happened at its recent times"),
                       ("pause", "stop starting runs"), ("resume", "start runs again from now"),
                       ("run", "start one run now and print its ID"), ("remove", "delete a schedule; its runs remain")):
        action = actions.add_parser(name, help=text, parents=[listing if name in ("show", "pause", "resume") else common])
        action.add_argument("schedule", help="schedule name, ID or the ID's first characters")
        if name == "show":
            action.add_argument("--limit", type=int, default=10, help="how many recent times to list")

    sub = command("budget", budget, "Show this month's spending and the workspace budget, or set it (administrators).")
    actions = sub.add_subparsers(dest="budget_command", metavar="ACTION")
    actions.add_parser("show", help="this month's spending, the budget and its alerts (the default)", parents=[listing])
    setter = actions.add_parser("set", help="set the monthly limit in USD, its alerts and what happens at the limit",
                                parents=[listing])
    setter.add_argument("limit", metavar="USD", help="the monthly limit, such as 50 or 12.50")
    alerts = setter.add_mutually_exclusive_group()
    alerts.add_argument("--alert", type=int, action="append", metavar="PERCENT",
                        help="alert at this share of the limit; repeat for each, up to four (default: keep, or 80)")
    alerts.add_argument("--no-alerts", action="store_true", help="alert only when the limit is reached")
    reached = setter.add_mutually_exclusive_group()
    reached.add_argument("--stop", dest="enforcement", action="store_const", const="block",
                         help="at the limit, refuse real-model runs and stop model calls")
    reached.add_argument("--notify", dest="enforcement", action="store_const", const="notify",
                         help="at the limit, only alert (the default for a new budget)")
    actions.add_parser("remove", help="remove the budget", parents=[common])

    sub = command("listen", listen, "Receive webhooks on this machine and verify each delivery's signature.")
    sub.add_argument("--port", type=int, default=8787)
    sub.add_argument("--bind", default="127.0.0.1", help="address to listen on, default 127.0.0.1")
    sub.add_argument("--forward-url", metavar="URL",
                     help="the URL AgentOS should deliver to, default http://host.docker.internal:PORT/")
    sub.add_argument("--event", action="append", choices=EVENTS, help="repeat for each event; default all")
    sub.add_argument("--include-output", action="store_true", help="include run output in run.succeeded events")
    sub.add_argument("--no-test", action="store_true", help="do not send a test event at start")
    sub.add_argument("--keep", action="store_true",
                     help="keep the webhook when you stop listening, until a later listen on this address")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if not hasattr(args, "handler"):
        parser().print_help(sys.stderr)
        return USAGE
    try:
        return args.handler(args)
    except UsageError as error:
        err(f"agentos: {error}")
        return USAGE
    except ApiError as error:
        err(f"agentos: {error.message} ({error.code})")
        if error.status == 401:
            err("The access token was refused or has expired. Log in again with: agentos login")
        elif error.status == 403:
            err("Your role in this workspace does not allow this.")
        return API
    except KeyboardInterrupt:
        return 130
