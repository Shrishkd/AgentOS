"""Exercise workspace webhooks through the real API, worker pool and a receiver in the test network.

hooks.fixture.internal is a local webhook host, so workers deliver to the receiver fixture over HTTP.
hooks.fixture.test is a public webhook host that resolves to a private Docker address, so workers must
refuse to contact it. Signatures are verified here independently of the code that makes them.
"""
import base64
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import subprocess
from time import time
from urllib.request import Request, urlopen
from uuid import uuid4

from check_registry import request_json
from check_workers import wait_for

LOCAL = "http://hooks.fixture.internal:9100"
PUBLIC = "https://hooks.fixture.test"


def signatures(delivery, secrets):
    """Which v1 signatures in the header verify with any of the secrets, as a Standard Webhooks receiver checks."""
    headers = delivery["headers"]
    stamp = int(headers["webhook-timestamp"])
    assert abs(time() - stamp) < 300, stamp
    content = f"{headers['webhook-id']}.{stamp}.{delivery['body']}".encode()
    valid = {"v1," + base64.b64encode(hmac.new(base64.b64decode(s.removeprefix("whsec_")), content,
                                               hashlib.sha256).digest()).decode() for s in secrets}
    return [signature in valid for signature in headers["webhook-signature"].split(" ")]


def check_webhooks(base, run_path, developer, compose, sql, browser=False):
    root = run_path.split("/runs/")[0]
    tenant = root.rsplit("/", 1)[1]

    def identity(subject, role):
        compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", "first", "--subject", subject,
                "--role", role, capture=True)
        return compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", subject, capture=True)

    admin = identity("webhook-admin", "admin")
    reviewer = identity("webhook-reviewer", "approver")

    def call(path, method="GET", body=None, token=admin, expected=200):
        status, data, _ = request_json(base + root + path, method, body, token, str(uuid4()))
        assert status == expected, (path, status, data)
        return data

    def refused(body, code):
        status, data, _ = request_json(base + root + "/webhooks", "POST", body, admin)
        assert status == 422 and data["error"]["code"] == code, (body, status, data)
        return data["error"]["message"]

    def received(path):
        raw = compose("exec", "-T", "webhook-fixture", "python", "-c", "import urllib.request; print(urllib.request"
                      ".urlopen('http://127.0.0.1:9100/received').read().decode())", capture=True)
        return [d for d in json.loads(raw) if d["path"] == path]

    def deliveries(hook, query=""):
        return call(f"/webhooks/{hook['id']}/deliveries?limit=100{query}")["items"]

    def create(path, events, **extra):
        hook = call("/webhooks", "POST", {"url": path, "events": events, **extra}, expected=201)
        assert hook["secret"].startswith("whsec_") and hook["enabled"] and hook["secret_current"], hook
        assert "secret" not in call("/webhooks/" + hook["id"])
        return hook

    # Only administrators manage webhooks, and only on hosts the operator allows.
    assert call("/webhooks/hosts", token=developer) == {"hosts": ["hooks.fixture.test"],
        "local_hosts": ["hooks.fixture.internal"], "events": ["run.succeeded", "run.failed", "run.cancelled",
                                                              "run.timed_out", "run.waiting_for_approval",
                                                              "budget.threshold_reached", "budget.limit_reached"]}
    call("/webhooks", token=developer, expected=403)
    call("/webhooks", "POST", {"url": LOCAL + "/ok", "events": ["run.failed"]}, developer, 403)
    assert "hooks.example.com" in refused({"url": "https://hooks.example.com/x", "events": ["run.failed"]},
                                          "webhook_host_not_allowed")
    assert "https:// on port 443" in refused({"url": "http://hooks.fixture.test/x", "events": ["run.failed"]},
                                             "invalid_request")
    for events in ([], ["run.failed", "run.failed"], ["run.started"]):
        refused({"url": LOCAL + "/ok", "events": events}, "invalid_request")
    # The API stores signing secrets but has no privilege to read them back.
    assert sql("SELECT has_column_privilege('agentos_api','webhook_secrets','ciphertext','SELECT')") == "f"

    ok = create(LOCAL + "/ok", ["run.succeeded", "run.failed", "run.waiting_for_approval"], include_output=True,
                description="Fixture receiver")
    flaky = create(LOCAL + "/flaky", ["run.succeeded"])
    denied = create(PUBLIC + "/hook", ["run.succeeded"])
    quiet = create(LOCAL + "/quiet", ["run.succeeded"])
    assert call("/webhooks/" + quiet["id"], "PATCH", {"enabled": False})["enabled"] is False
    call("/webhooks/" + quiet["id"], "PATCH", {}, expected=422)
    changed = call("/webhooks/" + quiet["id"], "PATCH", {"events": ["run.cancelled", "run.succeeded"],
                                                          "description": "Paused receiver", "include_output": True})
    assert (changed["events"], changed["description"], changed["include_output"], changed["enabled"]) == (
        ["run.cancelled", "run.succeeded"], "Paused receiver", True, False), changed
    call("/webhooks/" + quiet["id"], "PATCH", {"url": "https://hooks.example.com/x"}, expected=422)

    tools = [call("/tools", "POST", {"name": name})["id"] for name in ("calculator", "save_report")]
    agent = call("/agents", "POST", {"name": "Webhook source"}, developer, 201)
    versions = "/agents/" + agent["id"] + "/versions"
    version = call(versions, "POST", {"instructions": "Use the requested tool.", "model": "deterministic",
                   "provider": "mock", "tool_version_ids": tools,
                   "limits": {"max_steps": 3, "max_tokens": 20000, "timeout_seconds": 300}}, developer, 201)["id"]
    call(versions + "/" + version + "/publish", "POST", token=developer)

    def submit(name, args):
        body = {"agent_version_id": version, "input": {"tool_call": {"name": name, "arguments": args}}}
        return call("/runs", "POST", body, developer, 201)["id"]

    def settled(run, state):
        wait_for(lambda: call("/runs/" + run, token=developer)["status"] == state, f"Expected {state} for {run}")
        return call("/runs/" + run, token=developer)

    compose("start", "worker", "publisher")
    succeeded = settled(submit("calculator", {"expression": "6*7"}), "SUCCEEDED")
    failed = settled(submit("calculator", {}), "FAILED")
    waiting = submit("save_report", {"title": "Webhook review", "sections": ["Ready."]})
    settled(waiting, "WAITING_FOR_APPROVAL")
    proposal, = [a for a in call("/approvals?status=pending", token=reviewer)["items"] if a["run_id"] == waiting]
    call("/approvals/" + proposal["id"] + "/decision", "POST",
         {"decision": "reject", "action_digest": proposal["action_digest"]}, reviewer)
    settled(waiting, "FAILED")

    # Each event reaches the receiver once, signed with the webhook's secret and in the documented shape.
    wait_for(lambda: len(received("/ok")) == 4, "Expected four deliveries to /ok")
    events = {}
    for delivery in received("/ok"):
        assert signatures(delivery, [ok["secret"]]) == [True], delivery
        assert delivery["host"] == "hooks.fixture.internal:9100"
        payload = json.loads(delivery["body"])
        assert payload["data"]["tenant_id"] == tenant and payload["data"]["run"]["agent_name"] == "Webhook source"
        datetime.fromisoformat(payload["timestamp"])
        events[(payload["data"]["run"]["id"], payload["type"])] = (delivery, payload)
    assert set(events) == {(succeeded["id"], "run.succeeded"), (failed["id"], "run.failed"),
                           (waiting, "run.waiting_for_approval"), (waiting, "run.failed")}, set(events)
    assert events[(succeeded["id"], "run.succeeded")][1]["data"]["run"]["output"] == succeeded["output"]
    assert events[(failed["id"], "run.failed")][1]["data"]["run"]["failure_reason"] == "invalid_tool_arguments"
    assert events[(waiting, "run.failed")][1]["data"]["run"]["failure_reason"] == "approval_rejected"
    approvals = events[(waiting, "run.waiting_for_approval")][1]["data"]["approvals"]
    assert [(a["id"], a["tool_name"], a["risk"]) for a in approvals] == [(proposal["id"], "save_report", "high")]
    logged = {d["id"]: d for d in deliveries(ok)}
    assert {d["headers"]["webhook-id"] for d, _ in events.values()} == set(logged)
    assert all(d["status"] == "delivered" and d["attempts"] == 1 and d["response_status"] == 204
               for d in logged.values()), logged
    first, _ = events[(succeeded["id"], "run.succeeded")]
    detail = call(f"/webhooks/{ok['id']}/deliveries/{first['headers']['webhook-id']}")
    assert detail["body"] == first["body"] and detail["run_id"] == succeeded["id"]

    # A failed attempt is retried with the same webhook-id and body.
    wait_for(lambda: deliveries(flaky)[0]["status"] == "delivered", "Expected the flaky receiver to get its retry")
    retried, = deliveries(flaky)
    assert (retried["attempts"], retried["response_status"]) == (2, 200), retried
    attempts = received("/flaky")
    assert len(attempts) == 2 and len({a["headers"]["webhook-id"] for a in attempts}) == 1
    assert attempts[0]["body"] == attempts[1]["body"] and attempts[0]["headers"]["webhook-id"] == retried["id"]
    # Output goes only to webhooks that ask for it.
    assert "output" not in json.loads(attempts[0]["body"])["data"]["run"]

    # A public host that resolves to a private address is never contacted, and the attempt is retried later.
    # Its first retry follows five seconds later, so by now it may have made a second attempt.
    wait_for(lambda: deliveries(denied)[0]["attempts"] >= 1, "Expected a refused attempt")
    pending, = deliveries(denied)
    assert (pending["status"], pending["error"]) == ("pending", "webhook_destination_denied"), pending
    assert pending["next_attempt_at"] > pending["last_attempt_at"] and received("/hook") == []
    call(f"/webhooks/{denied['id']}/deliveries/{pending['id']}/retry", "POST", expected=409)
    # A paused webhook queues nothing.
    assert deliveries(quiet) == [] and received("/quiet") == []

    # A test event, a rotated secret that keeps signing for a day, then one that stops at once.
    def test_event(secrets):
        before = len(received("/ok"))
        sent = call(f"/webhooks/{ok['id']}/test", "POST", expected=202)
        assert (sent["event"], sent["run_id"]) == ("webhook.test", None)
        wait_for(lambda: len(received("/ok")) == before + 1, "Expected a test delivery")
        delivery = received("/ok")[-1]
        payload = json.loads(delivery["body"])
        assert payload["type"] == "webhook.test" and payload["data"]["webhook_id"] == ok["id"]
        return signatures(delivery, secrets)

    assert test_event([ok["secret"]]) == [True]
    rotated = call(f"/webhooks/{ok['id']}/rotate-secret", "POST", expected=200)
    assert rotated["secret"] != ok["secret"] and rotated["previous_secret_expires_at"]
    assert test_event([rotated["secret"]]) == [True, False]
    assert test_event([ok["secret"]]) == [False, True]
    replaced = call(f"/webhooks/{ok['id']}/rotate-secret", "POST", {"keep_previous": False})
    assert replaced["previous_secret_expires_at"] is None
    assert test_event([replaced["secret"]]) == [True] and test_event([ok["secret"], rotated["secret"]]) == [False]

    # Sending a delivery again repeats it exactly.
    before = len(received("/ok"))
    again = call(f"/webhooks/{ok['id']}/deliveries/{first['headers']['webhook-id']}/retry", "POST", expected=202)
    assert again["status"] == "pending"
    wait_for(lambda: len(received("/ok")) == before + 1, "Expected the delivery again")
    repeat = received("/ok")[-1]
    assert (repeat["headers"]["webhook-id"], repeat["body"]) == (first["headers"]["webhook-id"], first["body"])

    # 410 Gone stops a webhook until an administrator resumes it.
    gone = create(LOCAL + "/gone", ["run.succeeded"])
    call(f"/webhooks/{gone['id']}/test", "POST", expected=202)
    wait_for(lambda: not call("/webhooks/" + gone["id"])["enabled"], "Expected 410 to disable the webhook")
    stopped = call("/webhooks/" + gone["id"])
    assert stopped["disabled_reason"] == "receiver_gone" and stopped["last_delivery"]["error"] == "receiver_gone"
    settled(submit("calculator", {"expression": "1+1"}), "SUCCEEDED")
    wait_for(lambda: len(deliveries(flaky)) == 2, "Expected the next run's delivery")
    assert len(deliveries(gone)) == 1
    resumed = call("/webhooks/" + gone["id"], "PATCH", {"enabled": True})
    assert resumed["enabled"] and resumed["disabled_reason"] is None

    # Deleting a webhook removes its deliveries and secrets with it.
    with urlopen(Request(base + root + "/webhooks/" + flaky["id"], method="DELETE",
                         headers={"Authorization": "Bearer " + admin}), timeout=15) as reply:
        assert reply.status == 204
    call("/webhooks/" + flaky["id"], expected=404)
    assert sql(f"""SELECT (SELECT count(*) FROM webhook_deliveries WHERE webhook_id='{flaky["id"]}')
        + (SELECT count(*) FROM webhook_secrets WHERE webhook_id='{flaky["id"]}')""") == "0"
    actions = sql(f"""SELECT string_agg(DISTINCT action, ',' ORDER BY action) FROM audit_events
        WHERE tenant_id='{tenant}' AND action LIKE 'webhook.%'""")
    assert actions == ("webhook.created,webhook.deleted,webhook.delivery_retried,webhook.secret_rotated,"
                       "webhook.test_sent,webhook.updated"), actions
    if browser:
        subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser", "--",
                        "webhooks.spec.ts"], cwd=Path(__file__).resolve().parents[1] / "dashboard", check=True,
                       env={**os.environ, "AGENTOS_TEST_URL": base, "AGENTOS_TEST_TENANT": tenant,
                            "AGENTOS_TEST_ADMIN": admin})
    compose("stop", "worker", "publisher")
    print("Webhook checks passed: administrator-only setup, allow-lists, signed deliveries for every run event, "
          "retries with the same ID and body, private-address refusal, pausing, test events, secret rotation, "
          "redelivery, 410 handling and deletion.", flush=True)
