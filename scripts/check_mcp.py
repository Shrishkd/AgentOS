"""Exercise workspace MCP servers through the real API, worker discovery and dispatch.

The fixture host is allowed but resolves to a private Docker address, so the worker must refuse to
connect for discovery and for calls: nothing leaves the machine. A discovery result is then written
directly, as a worker would, to check importing, schema checks, approval and dispatch.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import Request, urlopen
from uuid import uuid4

from check_registry import request_json
from check_workers import wait_for

HOST = "api.fixture.test"
REPO = {"type": "object", "properties": {"repo": {"type": "string", "description": "owner/name"}},
        "required": ["repo"], "additionalProperties": False}
DISCOVERED = [
    {"name": "lookup", "title": "Look up", "description": "Look up a repository.", "input_schema": REPO,
     "read_only_hint": True, "destructive_hint": False, "problem": None},
    {"name": "create-item", "title": None, "description": "Create an item in a repository.", "input_schema": REPO,
     "read_only_hint": False, "destructive_hint": True, "problem": None},
    {"name": "search", "title": None, "description": "Search repositories.", "input_schema": REPO,
     "read_only_hint": True, "destructive_hint": False, "problem": None},
    {"name": "broken", "title": None, "description": "", "input_schema": None, "read_only_hint": False,
     "destructive_hint": True, "problem": "The input schema must describe a JSON object"},
]


def check_mcp(base, run_path, developer, compose, sql, browser=False):
    root = run_path.split("/runs/")[0]
    tenant = root.rsplit("/", 1)[1]
    compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", "first", "--subject", "mcp-admin",
            "--role", "admin", capture=True)
    admin = compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", "mcp-admin", capture=True)
    reviewer_subject = "mcp-reviewer"
    compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", "first", "--subject", reviewer_subject,
            "--role", "approver", capture=True)
    reviewer = compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", reviewer_subject,
                       capture=True)

    def call(path, method="GET", body=None, token=developer, expected=200):
        status, data, _ = request_json(base + root + path, method, body, token, str(uuid4()))
        assert status == expected, (path, status, data)
        return data

    def refused(path, body, code, expected=422):
        status, data, _ = request_json(base + root + path, "POST", body, admin, str(uuid4()))
        assert (status, data["error"]["code"]) == (expected, code), (body, status, data)

    def settled(path, state):
        wait_for(lambda: call(path)["status"] == state, f"Expected {state} for {path}")

    def ready(server_id):
        # Write a discovery result as a worker would after listing the server's tools.
        sql(f"""UPDATE mcp_servers SET status='ready',sync_error=NULL,era='modern',protocol_version='2026-07-28',
            server_info='{{"name":"mcpfixture"}}'::jsonb,tools=$json${json.dumps(DISCOVERED)}$json$::jsonb,
            synced_at=now() WHERE id='{server_id}'""")

    body = {"name": "mcpfixture", "url": f"https://{HOST}/mcp"}
    call("/mcp-servers", "POST", body, developer, 403)
    refused("/mcp-servers", {**body, "url": "https://mcp.not-allowed.test/mcp"}, "tool_host_not_allowed")
    refused("/mcp-servers", {**body, "auth": {"type": "bearer", "secret": "no_such_secret"}}, "unknown_secret")
    refused("/mcp-servers", {**body, "url": f"https://{HOST}/mcp/{{tenant}}"}, "invalid_request")
    refused("/mcp-servers", {**body, "name": "Fixture"}, "invalid_request")
    server = call("/mcp-servers", "POST", body, admin, 201)
    assert (server["status"], server["tools"]) == ("requested", [])
    refused("/mcp-servers", body, "mcp_server_name_conflict", 409)
    path = "/mcp-servers/" + server["id"]
    refused(path + "/tools", {"tools": [{"name": "lookup"}]}, "mcp_not_discovered", 409)

    # A worker discovers in the background. The fixture's private address must be refused.
    compose("start", "worker", "publisher")
    settled(path, "failed")
    assert call(path)["sync_error"] == "tool_destination_denied"
    ready(server["id"])

    imported = call(path + "/tools", "POST", {"tools": [{"name": "lookup", "read_only": True},
                                                       {"name": "create-item"}]}, admin, 201)["items"]
    lookup, create = imported
    assert (lookup["name"], lookup["definition"]["risk"], lookup["definition"]["idempotency"]) == (
        "mcpfixture_lookup", "low", "read_only")
    assert (create["name"], create["definition"]["risk"], create["definition"]["idempotency"]) == (
        "mcpfixture_create_item", "high", "at_most_once")
    assert lookup["definition"]["mcp"] == {"server": "mcpfixture", "url": f"https://{HOST}/mcp", "tool": "lookup",
                                           "era": "modern", "read_only": True}
    again = call(path + "/tools", "POST", {"tools": [{"name": "lookup", "read_only": True}]}, admin, 200)["items"]
    assert again[0]["id"] == lookup["id"]
    refused(path + "/tools", {"tools": [{"name": "broken"}]}, "mcp_tool_unusable")
    refused(path + "/tools", {"tools": [{"name": "missing"}]}, "unknown_mcp_tool")

    agent = call("/agents", "POST", {"name": "MCP tools"}, expected=201)
    versions = "/agents/" + agent["id"] + "/versions"
    version = call(versions, "POST", {"instructions": "Use the tool.", "model": "deterministic", "provider": "mock",
                                      "tool_version_ids": [lookup["id"], create["id"]],
                                      "limits": {"max_steps": 3, "max_tokens": 20000, "timeout_seconds": 300}},
                   expected=201)["id"]
    call(versions + "/" + version + "/publish", "POST")

    def submit(name, args):
        body = {"agent_version_id": version, "input": {"tool_call": {"name": name, "arguments": args}}}
        return "/runs/" + call("/runs", "POST", body, expected=201)["id"]

    def failed(run, reason, dispatched):
        settled(run, "FAILED")
        step = call(run + "/steps")[1]
        assert (call(run)["failure_reason"], step["dispatch_count"]) == (reason, dispatched), (run, step)

    # Arguments are checked against the server's own schema before anything is sent.
    failed(submit("mcpfixture_lookup", {"repo": 5}), "invalid_tool_arguments", 0)
    failed(submit("mcpfixture_lookup", {"repo": "acme/app", "extra": 1}), "invalid_tool_arguments", 0)
    run = submit("mcpfixture_lookup", {"repo": "acme/app"})
    failed(run, "tool_destination_denied", 1)
    offered = json.loads(sql(f"""SELECT request->'tools' FROM steps WHERE kind='model' AND ordinal=1
        AND run_id='{run.rsplit('/', 1)[1]}'"""))
    assert {t["function"]["name"]: t["function"]["parameters"] for t in offered} == {
        "mcpfixture_create_item": REPO, "mcpfixture_lookup": REPO}

    # A tool not marked read-only waits for a reviewer.
    run = submit("mcpfixture_create_item", {"repo": "acme/app"})
    settled(run, "WAITING_FOR_APPROVAL")
    proposal, = [a for a in call("/approvals?status=pending")["items"] if a["run_id"] == run.rsplit("/", 1)[1]]
    assert (proposal["tool_name"], proposal["arguments"]) == ("mcpfixture_create_item", {"repo": "acme/app"})
    call("/approvals/" + proposal["id"] + "/decision", "POST",
         {"decision": "reject", "action_digest": proposal["action_digest"]}, reviewer)
    failed(run, "approval_rejected", 0)

    # Discovering again replaces the result; deleting a server keeps the tools imported from it.
    assert call(path + "/discover", "POST", None, admin, 202)["status"] == "requested"
    settled(path, "failed")
    ready(server["id"])
    spare = call("/mcp-servers", "POST", {"name": "spare", "url": f"https://{HOST}/other"}, admin, 201)
    with urlopen(Request(base + root + "/mcp-servers/" + spare["id"], method="DELETE",
                         headers={"Authorization": "Bearer " + admin}), timeout=15) as reply:
        assert reply.status == 204
    call("/mcp-servers/" + spare["id"], expected=404)
    assert lookup["id"] in [t["id"] for t in call("/tools?limit=100")["items"] if t["enabled"]]
    actions = sql(f"""SELECT string_agg(DISTINCT action, ',') FROM audit_events
        WHERE tenant_id='{tenant}' AND action LIKE 'mcp_server.%'""")
    assert actions == "mcp_server.connected,mcp_server.disconnected,mcp_server.discovery_requested", actions
    if browser:
        subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser", "--",
                        "mcp.spec.ts"], cwd=Path(__file__).resolve().parents[1] / "dashboard", check=True,
                       env={**os.environ, "AGENTOS_TEST_URL": base, "AGENTOS_TEST_TENANT": tenant,
                            "AGENTOS_TEST_ADMIN": admin})
    compose("stop", "worker", "publisher")
    print("MCP checks passed: administrator-only connections, allow-list and secret checks, worker discovery with "
          "private-address refusal, import as versioned tools, schema checks, approval for writes, rediscovery "
          "and deletion.", flush=True)
