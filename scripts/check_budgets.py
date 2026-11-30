"""Exercise the workspace budget through the real API, a worker serving the priced fixture model and the
webhook receiver fixture.

The fixture model costs $1 per million input tokens and $2 per million output tokens, and each call reports
12 input and 4 output tokens: $0.00002 a call. Before a call, a worker reserves its worst case, which for
these prompts is far more than that, so a blocking budget with less room refuses the call.
"""
from datetime import UTC, datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import Request, urlopen
from uuid import uuid4

from check_registry import request_json
from check_webhooks import LOCAL, signatures
from check_workers import wait_for

CALL = Decimal("0.00002")
EVENTS = ["budget.threshold_reached", "budget.limit_reached"]


def check_budgets(base, run_path, developer, compose, sql, browser=False):
    root = run_path.split("/runs/")[0]
    tenant = root.rsplit("/", 1)[1]

    def identity(subject, role):
        compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", "first", "--subject", subject,
                "--role", role, capture=True)
        return compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", subject, capture=True)

    admin = identity("budget-admin", "admin")
    viewer = identity("budget-viewer", "viewer")

    def call(path, method="GET", body=None, token=admin, expected=200):
        status, data, _ = request_json(base + root + path, method, body, token, str(uuid4()))
        assert status == expected, (path, status, data)
        return data

    def delete(path, expected=204):
        try:
            with urlopen(Request(base + root + path, method="DELETE", headers={"Authorization": "Bearer " + admin}),
                         timeout=15) as reply:
                assert reply.status == expected
        except Exception as error:  # urllib raises for 4xx answers
            assert getattr(error, "code", None) == expected, error

    def received():
        raw = compose("exec", "-T", "webhook-fixture", "python", "-c", "import urllib.request; print(urllib.request"
                      ".urlopen('http://127.0.0.1:9100/received').read().decode())", capture=True)
        return [d for d in json.loads(raw) if d["path"] == "/ok/budget"]

    def budget(token=admin):
        return call("/budget", token=token)

    def spent():
        return Decimal(budget()["spent_usd"])

    def put(limit, thresholds, enforcement="notify"):
        return call("/budget", "PUT", {"monthly_limit_usd": str(limit), "alert_thresholds": thresholds,
                                       "enforcement": enforcement})

    # Every member sees this month's spending. Only administrators set or remove the budget.
    status = budget(viewer)
    assert status["budget"] is None and status["remaining_usd"] is None, status
    assert not status["exhausted"] and not status["blocking"] and status["alerts"] == []
    start = datetime.fromisoformat(status["period_start"])
    now = datetime.now(UTC)
    assert (start.day, start.hour, start.utcoffset().total_seconds()) == (1, 0, 0) and start <= now
    assert datetime.fromisoformat(status["period_end"]) > now
    call("/budget", "PUT", {"monthly_limit_usd": 10}, developer, 403)
    delete("/budget", 404)
    for wrong in ({"monthly_limit_usd": 0}, {"monthly_limit_usd": 5, "alert_thresholds": [100]},
                  {"monthly_limit_usd": 5, "alert_thresholds": [50, 50]},
                  {"monthly_limit_usd": 5, "enforcement": "stop"}, {"monthly_limit_usd": "0.0000001"}):
        call("/budget", "PUT", wrong, expected=422)

    hook = call("/webhooks", "POST", {"url": LOCAL + "/ok/budget", "events": EVENTS, "description": "Budget alerts"},
                expected=201)
    agent = call("/agents", "POST", {"name": "Budget source"}, developer, 201)
    versions = "/agents/" + agent["id"] + "/versions"

    def publish(provider):
        version = call(versions, "POST", {"instructions": "Answer briefly.", "provider": provider,
                       "model": "deterministic" if provider == "mock" else "fixture-model",
                       "limits": {"max_steps": 3, "max_tokens": 8000, "timeout_seconds": 90}}, developer, 201)["id"]
        call(versions + "/" + version + "/publish", "POST", token=developer)
        return version

    remote, mock = publish("openai-compatible"), publish("mock")

    def run(version, state="SUCCEEDED", reason=None):
        run_id = call("/runs", "POST", {"agent_version_id": version, "input": {"mode": "plain"}}, developer, 201)["id"]
        wait_for(lambda: call("/runs/" + run_id, token=developer)["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT"},
                 f"Budget run stalled: {run_id}")
        record = call("/runs/" + run_id, token=developer)
        assert (record["status"], record["failure_reason"]) == (state, reason), record
        return record

    compose("start", "worker", "publisher")
    run(remote)
    first = spent()
    assert first >= CALL, first

    # A budget whose first threshold spending has already passed alerts at once. The next threshold alerts
    # when a call's cost reaches it, in the worker's transaction.
    roomy = 2 * first + 2 * CALL
    status = put(roomy, [50, 25])
    assert status["budget"]["alert_thresholds"] == [25, 50] and status["budget"]["enforcement"] == "notify"
    assert [a["threshold_percent"] for a in status["alerts"]] == [25], status["alerts"]
    assert Decimal(status["remaining_usd"]) == roomy - first and not status["exhausted"]
    run(remote)
    assert [a["threshold_percent"] for a in budget()["alerts"]] == [50, 25]
    # Saving the same budget again sends nothing new.
    assert len(put(roomy, [25, 50])["alerts"]) == 2

    # A lower limit arms the alerts again. Reaching it alerts, and a notify-only budget still runs work.
    tight = spent() + CALL / 2
    assert [a["threshold_percent"] for a in put(tight, [])["alerts"]] == [50, 25]
    run(remote)
    status, reached = budget(), spent()
    assert status["exhausted"] and not status["blocking"] and Decimal(status["remaining_usd"]) == 0, status
    assert [(a["threshold_percent"], Decimal(a["limit_usd"])) for a in status["alerts"]][0] == (100, tight)
    run(remote)

    # Each alert reaches the receiver once, signed, in the documented shape, with the spending that reached it.
    wait_for(lambda: len(received()) == 3, "Expected three budget alerts at the receiver")
    alerts = set()
    for delivery in received():
        assert signatures(delivery, [hook["secret"]]) == [True], delivery
        payload = json.loads(delivery["body"])
        data = payload["data"]["budget"]
        assert payload["data"]["tenant_id"] == tenant and data["period"] == start.strftime("%Y-%m")
        assert data["resets_at"] == datetime.fromisoformat(status["period_end"]).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert data["enforcement"] == "notify" and "E" not in data["spent_usd"] + data["monthly_limit_usd"]
        alerts.add((payload["type"], data["threshold_percent"], Decimal(data["monthly_limit_usd"]),
                    Decimal(data["spent_usd"])))
    assert alerts == {("budget.threshold_reached", 25, roomy, first),
                      ("budget.threshold_reached", 50, roomy, first + CALL),
                      ("budget.limit_reached", 100, tight, reached)}, alerts
    logged = call(f"/webhooks/{hook['id']}/deliveries")["items"]
    assert {(d["event"], d["run_id"], d["status"]) for d in logged} == {
        ("budget.threshold_reached", None, "delivered"), ("budget.limit_reached", None, "delivered")}, logged

    # A blocking budget refuses new real-model runs once it is used up. Free mock runs still run.
    status = put(tight, [], "block")
    assert status["blocking"] and len(status["alerts"]) == 3, status
    code, data, headers = request_json(base + root + "/runs", "POST", {"agent_version_id": remote,
                                       "input": {"mode": "plain"}}, developer, str(uuid4()))
    assert code == 429 and data["error"]["code"] == "budget_exhausted", (code, data)
    assert 0 < int(headers["Retry-After"]) <= 31 * 86400 and "administrator" in data["error"]["message"]
    run(mock)

    # A run admitted below the limit still stops before a call that could pass it, and spends nothing.
    before = spent()
    put(before + CALL, [], "block")
    failed = run(remote, "FAILED", "workspace_budget_exhausted")
    assert call(f"/runs/{failed['id']}/usage", token=developer)["items"] == [] and spent() == before

    # Raising the limit lets real-model runs through again.
    put(before + 1, [80], "block")
    run(remote)
    assert not budget()["blocking"]

    # Removing the budget stops alerts and refusals. Spending stays visible.
    delete("/budget")
    status = budget(viewer)
    assert status["budget"] is None and Decimal(status["spent_usd"]) > before, status
    delete("/budget", 404)
    actions = sql(f"""SELECT string_agg(action || ':' || n, ',' ORDER BY action) FROM (SELECT action,count(*) AS n
        FROM audit_events e JOIN users u ON u.id=e.actor_id WHERE e.tenant_id='{tenant}' AND u.subject='budget-admin'
        AND action LIKE 'budget.%' GROUP BY action) a""")
    assert actions == "budget.removed:1,budget.updated:6", actions
    if browser:
        # The browser test sets, changes and removes a budget of its own.
        subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser", "--",
                        "budgets.spec.ts"], cwd=Path(__file__).resolve().parents[1] / "dashboard", check=True,
                       env={**os.environ, "AGENTOS_TEST_URL": base, "AGENTOS_TEST_TENANT": tenant,
                            "AGENTOS_TEST_ADMIN": admin, "AGENTOS_TEST_VIEWER": viewer})
        delete("/budget", 404)
    delete(f"/webhooks/{hook['id']}")
    compose("stop", "worker", "publisher")
    print("Budget checks passed: spending for every member, administrator-only budgets, alerts when set and "
          "when a call reaches a threshold, signed budget webhooks, notify-only and blocking limits, the "
          "pre-call stop, raising and removing the limit.", flush=True)
