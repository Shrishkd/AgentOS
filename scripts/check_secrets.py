"""Exercise workspace secrets through the real API, database roles and worker pool.

The values here are test strings, not real credentials. The tool's host resolves to a private
Docker address, so the worker opens the secret and then refuses to connect: nothing leaves the machine.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from check_registry import request_json
from check_workers import wait_for

HOST = "api.fixture.test"
FIRST, SECOND = "fixture-secret-0001-alpha", "fixture-secret-0002-bravo"


def check_secrets(base, run_path, developer, compose, sql, browser=False):
    root = run_path.split("/runs/")[0]
    tenant = root.rsplit("/", 1)[1]
    compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", "first", "--subject", "secret-admin",
            "--role", "admin", capture=True)
    admin = compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", "secret-admin", capture=True)

    def call(path, method="GET", body=None, token=developer, expected=200):
        status, data, _ = request_json(base + root + path, method, body, token, str(uuid4()))
        assert status == expected, (path, status, data)
        return data

    def delete(path, token):
        request = Request(base + root + path, method="DELETE", headers={"Authorization": "Bearer " + token})
        try:
            with urlopen(request, timeout=15) as response:
                return response.status
        except HTTPError as error:
            return error.code

    def failed(path, reason, dispatched):
        wait_for(lambda: call(path)["status"] == "FAILED", f"Expected FAILED for {path}")
        step = call(path + "/steps")[1]
        assert (call(path)["failure_reason"], step["dispatch_count"]) == (reason, dispatched), (path, step)

    def submit(version):
        body = {"agent_version_id": version, "input": {"tool_call": {"name": "fixture_private",
                                                                      "arguments": {"item": "42"}}}}
        return "/runs/" + call("/runs", "POST", body, expected=201)["id"]

    # Only administrators write secrets, and no response ever carries a value.
    call("/secrets/fixture_token", "PUT", {"value": FIRST}, developer, 403)
    created = call("/secrets/fixture_token", "PUT", {"value": FIRST}, admin, 201)
    assert set(created) == {"id", "name", "version", "created_at", "updated_at", "current", "used_by"}, created
    assert (created["version"], created["current"], created["used_by"]) == (1, True, [])
    assert call("/secrets/fixture_token", "PUT", {"value": SECOND}, admin, 200)["version"] == 2
    for body in ({"value": ""}, {"value": " padded"}, {"value": "two\nlines"}, {"value": "x" * 4097}):
        call("/secrets/fixture_token", "PUT", body, admin, 422)
    call("/secrets/Bad-Name", "PUT", {"value": FIRST}, admin, 422)
    listed = call("/secrets")
    assert [s["name"] for s in listed["items"]] == ["fixture_token"]
    assert FIRST not in json.dumps(listed) and SECOND not in json.dumps(listed)

    # The API's database role reads metadata but has no privilege on the ciphertext column.
    # psql prints a result for each statement, so the query's result is the last line.
    assert sql(f"SET ROLE agentos_api; SET agentos.tenant_id='{tenant}'; SELECT name FROM workspace_secrets"
               ).splitlines()[-1] == "fixture_token"
    try:
        sql(f"SET ROLE agentos_api; SET agentos.tenant_id='{tenant}'; SELECT ciphertext FROM workspace_secrets")
    except subprocess.CalledProcessError:
        pass
    else:
        raise AssertionError("The API role could read secret ciphertext")
    stored = sql("SELECT encode(ciphertext,'hex') FROM workspace_secrets WHERE name='fixture_token'")
    assert SECOND.encode().hex() not in stored and FIRST.encode().hex() not in stored

    tool = {"name": "fixture_private", "description": "Read a private item from the fixture service.",
            "url": f"https://{HOST}/v1/private/{{item}}", "parameters": [{"name": "item"}],
            "auth": {"type": "bearer", "secret": "fixture_token"}}
    status, data, _ = request_json(base + root + "/tools/http", "POST",
                                   {**tool, "auth": {"type": "bearer", "secret": "no_such_secret"}}, admin)
    assert (status, data["error"]["code"]) == (422, "unknown_secret"), data
    defined = call("/tools/http", "POST", tool, admin, 201)
    assert defined["definition"]["http"]["auth"] == {"type": "bearer", "secret": "fixture_token", "name": None}
    assert call("/secrets")["items"][0]["used_by"] == ["fixture_private"]
    agent = call("/agents", "POST", {"name": "Secret tools"}, expected=201)
    versions = "/agents/" + agent["id"] + "/versions"
    version = call(versions, "POST", {"instructions": "Use the tool.", "model": "deterministic", "provider": "mock",
                                      "tool_version_ids": [defined["id"]],
                                      "limits": {"max_steps": 3, "max_tokens": 20000, "timeout_seconds": 300}},
                   expected=201)["id"]
    call(versions + "/" + version + "/publish", "POST")
    compose("start", "worker", "publisher")

    # The worker opens the secret, then refuses the private address before sending anything.
    path = submit(version)
    failed(path, "tool_destination_denied", 1)
    run = path.rsplit("/", 1)[1]
    for value in (FIRST, SECOND):
        assert sql(f"""SELECT count(*) FROM steps WHERE run_id='{run}'
            AND request::text||coalesce(result::text,'') LIKE '%{value}%'""") == "0"
        assert sql(f"SELECT count(*) FROM run_events WHERE run_id='{run}' AND payload::text LIKE '%{value}%'") == "0"

    # A ciphertext copied to another name does not open there.
    call("/secrets/other_token", "PUT", {"value": "fixture-secret-0003-charlie"}, admin, 201)
    sql(f"""UPDATE workspace_secrets SET ciphertext=(SELECT ciphertext FROM workspace_secrets
        WHERE tenant_id='{tenant}' AND name='other_token') WHERE tenant_id='{tenant}' AND name='fixture_token'""")
    failed(submit(version), "tool_secret_unreadable", 0)

    # Deleting the secret stops the tool before anything is sent.
    assert delete("/secrets/fixture_token", developer) == 403
    assert delete("/secrets/fixture_token", admin) == 204
    assert delete("/secrets/fixture_token", admin) == 404
    failed(submit(version), "tool_secret_missing", 0)
    actions = sql(f"""SELECT string_agg(action, ',' ORDER BY created_at) FROM audit_events
        WHERE tenant_id='{tenant}' AND action LIKE 'secret.%'""")
    assert actions == "secret.set,secret.set,secret.set,secret.deleted", actions
    compose("stop", "worker", "publisher")
    if browser:
        subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser", "--",
                        "secrets.spec.ts"], cwd=Path(__file__).resolve().parents[1] / "dashboard", check=True,
                       env={**os.environ, "AGENTOS_TEST_URL": base, "AGENTOS_TEST_TENANT": tenant,
                            "AGENTOS_TEST_ADMIN": admin})
    print("Secret checks passed: administrator-only writes, no value in any response, no ciphertext for the API "
          "role, worker-side opening, binding to tenant and name, deletion and audit.", flush=True)
