"""Exercise workspace HTTP tools through the real API and worker pool.

The fixture host api.fixture.test is on the allow-list but resolves to a private Docker address,
so these checks never leave the machine: the worker must refuse to connect.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

from check_registry import request_json
from check_workers import wait_for

HOST = "api.fixture.test"


def check_http_tools(base, run_path, developer, compose, sql, browser=False):
    root = run_path.split("/runs/")[0]
    tenant = root.rsplit("/", 1)[1]

    def identity(subject, role):
        compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", "first", "--subject", subject,
                "--role", role, capture=True)
        return compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", subject, capture=True)

    admin = identity("http-tool-admin", "admin")
    reviewer = identity("http-tool-reviewer", "approver")

    def call(path, method="GET", body=None, token=developer, expected=200):
        status, data, _ = request_json(base + root + path, method, body, token, str(uuid4()))
        assert status == expected, (path, status, data)
        return data

    def refused(path, body, code, token=admin):
        status, data, _ = request_json(base + root + path, "POST", body, token, str(uuid4()))
        assert status in (409, 422) and data["error"]["code"] == code, (body, status, data)
        return data["error"]["message"]

    def published(tool_ids):
        version = call(versions, "POST", {"instructions": "Use the requested tool.", "model": "deterministic",
            "provider": "mock", "tool_version_ids": tool_ids,
            "limits": {"max_steps": 3, "max_tokens": 20000, "timeout_seconds": 300}}, expected=201)
        call(versions + "/" + version["id"] + "/publish", "POST")
        return version["id"]

    def submit(version, name, args):
        body = {"agent_version_id": version, "input": {"tool_call": {"name": name, "arguments": args}}}
        return "/runs/" + call("/runs", "POST", body, expected=201)["id"]

    def wait(path, state):
        wait_for(lambda: call(path)["status"] == state, f"Expected {state} for {path}")

    def tool_step(path):
        return call(path + "/steps")[1]

    assert call("/tools/http-hosts") == {"hosts": ["api.fixture.test", "api.open-meteo.com"]}
    lookup = {"name": "fixture_lookup", "description": "Look up an item in the fixture service.",
              "url": f"https://{HOST}/v1/items/{{item}}?view=full",
              "parameters": [{"name": "item", "description": "Item ID"},
                             {"name": "count", "type": "integer", "minimum": 1, "maximum": 5, "required": False}]}
    call("/tools/http", "POST", lookup, expected=403)
    refused("/tools/http", {**lookup, "url": "https://api.not-allowed.test/v1/items/{item}"}, "tool_host_not_allowed")
    refused("/tools/http", {**lookup, "name": "calculator"}, "tool_name_reserved")
    assert "must use an https:// URL" in refused("/tools/http", {**lookup, "url": f"http://{HOST}/v1/{{item}}"},
                                                 "invalid_request")
    assert "not a declared parameter" in refused("/tools/http", {**lookup, "parameters": []}, "invalid_request")

    # Each changed definition is a new immutable version; saving the same definition again changes nothing.
    first = call("/tools/http", "POST", lookup, admin, 201)
    assert (first["version"], first["definition"]["risk"], first["definition"]["idempotency"]) == (1, "low", "read_only")
    assert first["definition"]["input_schema"]["required"] == ["item"]
    assert call("/tools/http", "POST", lookup, admin, 200)["id"] == first["id"]
    second = call("/tools/http", "POST", {**lookup, "description": "Look up one fixture item."}, admin, 201)
    assert second["version"] == 2
    with ThreadPoolExecutor(2) as pool:
        racing = list(pool.map(lambda text: call("/tools/http", "POST", {**lookup, "description": text}, admin, 201),
                               ["Variant A", "Variant B"]))
    assert sorted(item["version"] for item in racing) == [3, 4]
    order = call("/tools/http", "POST", {
        "name": "fixture_order", "description": "Order items from the fixture service.", "method": "POST",
        "url": f"https://{HOST}/v1/orders", "parameters": [
            {"name": "item"}, {"name": "quantity", "type": "integer", "minimum": 1, "maximum": 5}]}, admin, 201)
    assert (order["definition"]["risk"], order["definition"]["idempotency"]) == ("high", "at_most_once")
    listed = {(t["name"], t["version"]) for t in call("/tools?limit=100")["items"]}
    assert {("fixture_lookup", n) for n in range(1, 5)} | {("fixture_order", 1)} <= listed

    agent = call("/agents", "POST", {"name": "HTTP tools"}, expected=201)
    versions = "/agents/" + agent["id"] + "/versions"
    body = {"instructions": "Use the tools.", "model": "deterministic", "provider": "mock",
            "limits": {"max_steps": 3, "max_tokens": 20000, "timeout_seconds": 300}}
    assert "one version of each tool" in refused(versions, {**body, "tool_version_ids": [first["id"], second["id"]]},
                                                 "invalid_tool_grant", developer)
    version = published([second["id"], order["id"]])
    compose("start", "worker", "publisher")

    # The host is allowed, but it resolves to a private address, so the worker never connects.
    path = submit(version, "fixture_lookup", {"item": "42", "count": 2})
    wait(path, "FAILED")
    step = tool_step(path)
    assert call(path)["failure_reason"] == "tool_destination_denied"
    assert (step["tool_name"], step["tool_version_id"], step["dispatch_count"]) == ("fixture_lookup", second["id"], 1)
    offered = json.loads(sql(f"""SELECT request->'tools' FROM steps WHERE kind='model' AND ordinal=1
        AND run_id='{path.rsplit('/', 1)[1]}'"""))
    assert sorted(t["function"]["name"] for t in offered) == ["fixture_lookup", "fixture_order"]
    assert next(t for t in offered if t["function"]["name"] == "fixture_lookup")["function"]["parameters"][
        "properties"]["count"]["maximum"] == 5

    # Arguments are checked against the definition before anything is sent.
    for args, code in [({"item": ".."}, "invalid_tool_arguments"), ({"item": "42", "count": 9}, "invalid_tool_arguments")]:
        path = submit(version, "fixture_lookup", args)
        wait(path, "FAILED")
        assert call(path)["failure_reason"] == code and tool_step(path)["dispatch_count"] == 0

    # A POST always waits for a reviewer, who sees the exact request arguments.
    write = {"item": "42", "quantity": 2}
    for case in ("reject", "unknown"):
        path = submit(version, "fixture_order", write)
        wait(path, "WAITING_FOR_APPROVAL")
        proposal, = [a for a in call("/approvals?status=pending")["items"] if a["run_id"] == path.rsplit("/", 1)[1]]
        assert (proposal["tool_name"], proposal["arguments"], proposal["risk"]) == ("fixture_order", write, "high")
        decision = {"decision": "reject" if case == "reject" else "approve", "action_digest": proposal["action_digest"]}
        if case == "unknown":
            # Simulate a worker that sent the request and stopped before recording the answer.
            sql(f"UPDATE steps SET dispatch_count=1 WHERE id='{tool_step(path)['id']}'")
        call("/approvals/" + proposal["id"] + "/decision", "POST", decision, reviewer)
        wait(path, "FAILED")
        expected = ("approval_rejected", 0) if case == "reject" else ("tool_outcome_unknown", 2)
        assert (call(path)["failure_reason"], tool_step(path)["dispatch_count"]) == expected

    # A disabled version cannot be granted to new versions.
    call("/tools/" + second["id"], "PATCH", {"enabled": False}, admin)
    refused(versions, {**body, "tool_version_ids": [second["id"]]}, "invalid_tool_grant", developer)
    call("/tools/" + second["id"], "PATCH", {"enabled": True}, admin)
    compose("stop", "worker", "publisher")
    if browser:
        subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser", "--",
                        "http-tools.spec.ts"], cwd=Path(__file__).resolve().parents[1] / "dashboard", check=True,
                       env={**os.environ, "AGENTOS_TEST_URL": base, "AGENTOS_TEST_TENANT": tenant,
                            "AGENTOS_TEST_ADMIN": admin})
    print("HTTP tool checks passed: allow-list, validation, immutable versions, grants, private-address refusal, "
          "argument checks, write approval and at-most-once delivery.", flush=True)
