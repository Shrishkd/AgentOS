"""Exercise routing through the real API and worker pool: requests in plain language reach an agent.

The fixture model routes like a real one through the choose_agent tool. It chooses the agent a request
names, answers 429 to "router busy" and plain text to "router confused", so the checks also see matching
words decide when the model cannot.
"""
from decimal import Decimal
import os
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

from check_registry import request_json
from check_schedules import delete_budget
from check_workers import wait_for

KEYWORD_REASON = "The router model gave no usable choice ({}), so matching words decided."


def check_routing(base, run_path, developer, compose, sql, browser=False):
    root = run_path.split("/runs/")[0]
    tenant = root.rsplit("/", 1)[1]

    def identity(subject, role, workspace="first"):
        workspace_id = compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", workspace,
                               "--subject", subject, "--role", role, capture=True)
        token = compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", subject, capture=True)
        return workspace_id, token

    _, viewer = identity("route-viewer", "viewer")
    _, admin = identity("route-admin", "admin")

    def call(path, method="GET", body=None, token=developer, expected=200, key=None, scope=root):
        status, data, _ = request_json(base + scope + path, method, body, token, key or str(uuid4()))
        assert status == expected, (path, status, data)
        return data

    def agent(name, description="", provider="openai-compatible", tools=(), publish=True):
        made = call("/agents", "POST", {"name": name, "description": description}, expected=201)
        version = call(f"/agents/{made['id']}/versions", "POST", {
            "instructions": "Answer the request.", "provider": provider,
            "model": "deterministic" if provider == "mock" else "fixture-model", "tool_version_ids": list(tools),
            "limits": {"max_steps": 6, "max_tokens": 20000, "timeout_seconds": 120}}, expected=201)
        if publish:
            call(f"/agents/{made['id']}/versions/{version['id']}/publish", "POST")
        return made, version["id"]

    def ask(prompt):
        return call("/routes", "POST", {"prompt": prompt}, expected=202)

    def decided(route):
        wait_for(lambda: call(f"/routes/{route['id']}")["status"] != "pending", f"Route {route['id']} stayed pending")
        return call(f"/routes/{route['id']}")

    def settled(run_id):
        wait_for(lambda: call(f"/runs/{run_id}")["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT"},
                 f"Routed run {run_id} did not end")
        return call(f"/runs/{run_id}")

    tool = compose("run", "--rm", "--no-deps", "-T", "operator", "install-text-length", "--tenant", "first",
                   capture=True)
    counter, counter_version = agent("Routing counter", "Counts the characters in a text.", tools=[tool])
    echo, echo_version = agent("Routing echo", "Repeats a parrot phrase back.")
    mock, _ = agent("Routing mock", "Echoes structured input.", provider="mock")
    hidden, _ = agent("Routing hidden", "Never chosen by the router.")
    draft, _ = agent("Routing draft", "Not published yet.", publish=False)

    # Developers change what the router reads about an agent, or take the agent out of routing.
    call(f"/agents/{hidden['id']}", "PATCH", {"routable": False}, viewer, 403)
    call(f"/agents/{hidden['id']}", "PATCH", {}, expected=422)
    changed = call(f"/agents/{hidden['id']}", "PATCH", {"routable": False, "description": "Kept out of routing."})
    assert (changed["routable"], changed["description"]) == (False, "Kept out of routing."), changed
    assert call(f"/agents/{hidden['id']}", token=viewer)["routable"] is False
    call(f"/agents/{uuid4()}", "PATCH", {"routable": True}, expected=404)

    # Candidates explain which agents the router can choose and why the others are left out.
    compose("start", "worker", "publisher")
    wait_for(lambda: any(c["agent_id"] == counter["id"] and c["eligible"]
                         for c in call("/routes/candidates", token=viewer)["items"]), "No worker serves fixture-model")
    listed = {c["name"]: c for c in call("/routes/candidates", token=viewer)["items"]}
    assert listed["Routing counter"]["tools"] == ["text_length"] and listed["Routing counter"]["model"] == "fixture-model"
    problems = {name: listed[name]["problem"] for name in ("Routing echo", "Routing mock", "Routing hidden",
                                                           "Routing draft")}
    assert problems == {"Routing echo": None, "Routing mock": "structured_input", "Routing hidden": "routing_off",
                        "Routing draft": "no_published_version"}, problems

    # Viewers may read routes but not ask. A repeated key returns the first route; a changed request conflicts.
    call("/routes", "POST", {"prompt": "hello"}, viewer, 403)
    call("/routes", "POST", {"prompt": "   "}, expected=422)
    key = str(uuid4())
    prompt = "Routing counter: how many characters are in strawberry?"
    first = call("/routes", "POST", {"prompt": prompt}, expected=202, key=key)
    assert first["status"] == "pending" and first["prompt"] == prompt and first["run_id"] is None, first
    assert call("/routes", "POST", {"prompt": prompt}, expected=200, key=key)["id"] == first["id"]
    call("/routes", "POST", {"prompt": prompt + "!"}, expected=409, key=key)

    # The model chooses the agent, and an ordinary run of its newest published version answers.
    routed = decided(first)
    assert (routed["status"], routed["method"], routed["agent_name"], routed["agent_version_id"]) == (
        "routed", "model", "Routing counter", counter_version), routed
    assert (routed["reason"], routed["model"], routed["usage_status"]) == (
        "The request names it.", "fixture-model", "reported"), routed
    assert (routed["input_tokens"], routed["output_tokens"], Decimal(routed["estimated_cost"])) == (
        40, 8, Decimal("0.000056")), routed
    considered = {c["name"] for c in routed["candidates"]}
    assert {"Routing counter", "Routing echo"} <= considered, considered
    assert not considered & {"Routing mock", "Routing hidden", "Routing draft"}, considered
    run = settled(routed["run_id"])
    assert (run["status"], run["output"], run["input"]) == ("SUCCEEDED", {"answer": "ok"}, {"request": prompt}), run
    assert (run["route_id"], run["agent_name"], run["submitter_id"]) == (
        routed["id"], "Routing counter", routed["submitter_id"]), run
    assert any(r["id"] == run["id"] and r["route_id"] == routed["id"] for r in call("/runs?search=Routing")["items"])
    assert call(f"/routes/{routed['id']}", token=viewer)["run_status"] == "SUCCEEDED"
    assert sql(f"SELECT submission_key FROM runs WHERE id='{run['id']}'") == f"route:{routed['id']}"

    # The model may decide that no agent fits. Then no run starts.
    unmatched = decided(ask("Book a table for two, nothing fits here"))
    assert (unmatched["status"], unmatched["method"], unmatched["reason"], unmatched["run_id"]) == (
        "unmatched", "model", "Nothing fits.", None), unmatched

    # When the model is rate-limited or answers without choosing, matching words decide.
    busy = decided(ask("router busy: say this parrot phrase back to me"))
    assert (busy["status"], busy["method"], busy["agent_name"], busy["usage_status"], busy["model_error"]) == (
        "routed", "keywords", "Routing echo", "rejected", "provider_rate_limited"), busy
    assert busy["reason"].startswith(KEYWORD_REASON.format("provider_rate_limited")), busy
    scores = {c["name"]: c["score"] for c in busy["candidates"]}
    assert scores["Routing echo"] == max(scores.values()) and scores["Routing echo"] > 0, scores
    assert settled(busy["run_id"])["status"] == "SUCCEEDED"
    confused = decided(ask("router confused: parrot phrase please"))
    assert (confused["method"], confused["agent_name"], confused["model_error"], confused["usage_status"]) == (
        "keywords", "Routing echo", "invalid_model_response", "reported"), confused
    nowhere = decided(ask("router busy: zzz qqq"))
    assert (nowhere["status"], nowhere["method"], nowhere["run_id"]) == ("unmatched", "keywords", None), nowhere

    # Routing calls count toward the workspace budget, and a used-up stopping budget refuses requests at once.
    spent = Decimal(call("/budget")["spent_usd"])
    priced = Decimal(sql(f"""SELECT coalesce(sum(estimated_cost),0) FROM routes WHERE tenant_id='{tenant}'
        AND usage_status='reported'"""))
    runs_spent = Decimal(sql(f"""SELECT coalesce(sum(CASE status WHEN 'reported' THEN estimated_cost
        WHEN 'unknown' THEN reserved_cost END),0) FROM usage_records WHERE tenant_id='{tenant}'
        AND created_at>=date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"""))
    assert priced > 0 and spent == priced + runs_spent, (spent, priced, runs_spent)
    call("/budget", "PUT", {"monthly_limit_usd": "0.000001", "enforcement": "block"}, admin)
    call("/routes", "POST", {"prompt": "Routing counter: count this"}, expected=429)
    delete_budget(base, root, admin)

    # A workspace without an agent the router can choose refuses at once.
    empty, empty_token = identity("route-empty", "developer", "routing-empty")
    call("/routes", "POST", {"prompt": "anything"}, empty_token, 422, scope=f"/v1/tenants/{empty}")
    assert call("/routes/candidates", token=empty_token, scope=f"/v1/tenants/{empty}")["items"] == []
    other = call(f"/routes/{routed['id']}", token=empty_token, scope=f"/v1/tenants/{empty}", expected=404)
    assert other["error"]["code"] == "not_found"

    # Requests nobody routed in time expire, and a route abandoned during its model call is finished by words
    # without a second call, its first call counted as unknown.
    compose("stop", "worker")
    stale, retried, abandoned = (ask(text) for text in (
        "Routing counter: stale request", "Routing counter: retried request", "Routing echo: parrot abandoned"))
    sql(f"UPDATE routes SET created_at=clock_timestamp()-interval '11 minutes' WHERE id='{stale['id']}'")
    sql(f"UPDATE routes SET attempts=3 WHERE id='{retried['id']}'")
    sql(f"""UPDATE routes SET attempts=1,model='fixture-model',usage_status='reserved',reserved_cost=0.25
        WHERE id='{abandoned['id']}'""")
    compose("start", "worker")
    expired, exhausted, recovered = decided(stale), decided(retried), decided(abandoned)
    assert (expired["status"], expired["failure"], expired["run_id"]) == ("failed", "expired", None), expired
    assert (exhausted["status"], exhausted["failure"]) == ("failed", "routing_attempts_exhausted"), exhausted
    assert (recovered["status"], recovered["method"], recovered["agent_name"], recovered["usage_status"],
            recovered["model_error"]) == ("routed", "keywords", "Routing echo", "unknown", "model_outcome_unknown")
    assert recovered["reason"].startswith(KEYWORD_REASON.format("model_outcome_unknown")), recovered
    assert sql(f"SELECT input_tokens IS NULL AND reserved_cost=0.25 FROM routes WHERE id='{abandoned['id']}'") == "t"

    # Newest first. The expired request now looks eleven minutes old.
    listing = [r["id"] for r in call("/routes?limit=100", token=viewer)["items"]]
    assert listing[:2] == [abandoned["id"], retried["id"]] and stale["id"] in listing[2:], listing[:3]
    assert {r["id"] for r in call("/routes?status=unmatched&limit=100")["items"]} >= {unmatched["id"], nowhere["id"]}
    actions = sql(f"""SELECT string_agg(DISTINCT action, ',' ORDER BY action) FROM audit_events
        WHERE tenant_id='{tenant}' AND action IN ('route.created','agent.updated')""")
    assert actions == "agent.updated,route.created", actions

    if browser:
        subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser", "--",
                        "routing.spec.ts"], cwd=Path(__file__).resolve().parents[1] / "dashboard", check=True,
                       env={**os.environ, "AGENTOS_TEST_URL": base, "AGENTOS_TEST_TENANT": tenant,
                            "AGENTOS_TEST_DEVELOPER": developer, "AGENTOS_TEST_VIEWER": viewer})
    compose("stop", "worker", "publisher")
    print("Routing checks passed: candidates and agent routing settings, idempotent requests and roles, the model's "
          "choice and its usage, unmatched requests, matching words when the model fails, budgets, expiry, retry "
          "limits and abandoned model calls.", flush=True)
