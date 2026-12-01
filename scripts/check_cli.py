"""Exercise the agentos command-line client against the real API and worker pool.

The CLI runs from the repository source, with its login kept in a temporary file, exactly as a user's
terminal or a CI job would run it.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

from check_registry import request_json
from check_workers import wait_for

ROOT = Path(__file__).resolve().parents[1]


def check_cli(base, run_path, developer, compose, sql):
    root = run_path.split("/runs/")[0]
    tenant = root.rsplit("/", 1)[1]

    def identity(subject, role):
        compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", "first", "--subject", subject,
                "--role", role, capture=True)
        return compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", subject, capture=True)

    admin = identity("cli-admin", "admin")
    reviewer = identity("cli-reviewer", "approver")
    home = tempfile.mkdtemp(prefix="agentos-cli-")
    base_env = {**os.environ, "PYTHONPATH": str(ROOT / "cli" / "src"), "AGENTOS_CONFIG": str(Path(home) / "cli.json"),
                "AGENTOS_URL": base, "AGENTOS_TENANT": tenant, "PYTHONIOENCODING": "utf-8"}

    def cli(*args, token=developer, expect=0, stdin=None):
        env = {**base_env, **({"AGENTOS_TOKEN": token} if token else {})}
        if not token:
            env.pop("AGENTOS_TOKEN", None)
        result = subprocess.run([sys.executable, "-m", "agentos_cli", *args], env=env, input=stdin, text=True,
                                capture_output=True, timeout=120, encoding="utf-8")
        assert result.returncode == expect, (args, result.returncode, result.stdout, result.stderr)
        return result.stdout, result.stderr

    def call(path, method="GET", body=None, token=developer, expected=200):
        status, data, _ = request_json(base + root + path, method, body, token, str(uuid4()))
        assert status == expected, (path, status, data)
        return data

    # A saved login: the token is checked, written to a private file and used by later commands.
    base_env.pop("AGENTOS_TOKEN", None)
    _, said = cli("login", "--tenant", tenant, "--token-stdin", token=None, stdin=developer + "\n")
    assert "Logged in to first as developer" in said, said
    assert json.loads(Path(home, "cli.json").read_text())["token"] == developer
    out, _ = cli("whoami", token=None)
    assert "first" in out and "developer" in out, out
    cli("logout", token=None)
    cli("whoami", token=None, expect=2)

    tools = [call("/tools", "POST", {"name": name}, admin)["id"] for name in ("calculator", "save_report")]
    agent = call("/agents", "POST", {"name": "CLI agent"}, expected=201)
    versions = "/agents/" + agent["id"] + "/versions"
    version = call(versions, "POST", {"instructions": "Use the requested tool.", "model": "deterministic",
                   "provider": "mock", "tool_version_ids": tools,
                   "limits": {"max_steps": 3, "max_tokens": 20000, "timeout_seconds": 300}}, expected=201)
    call(versions + "/" + version["id"] + "/publish", "POST")
    listed = {a["name"]: a for a in json.loads(cli("agents", "--json")[0])}
    assert listed["CLI agent"]["published_version"]["id"] == version["id"]

    def tool_call(name, arguments):
        return json.dumps({"tool_call": {"name": name, "arguments": arguments}})

    compose("start", "worker", "publisher")
    # Waiting runs print the answer on standard output and progress on standard error.
    out, said = cli("run", "CLI agent", "--input", tool_call("calculator", {"expression": "6*7"}), "--timeout", "60")
    assert json.loads(out) == {"value": 42} and "succeeded" in said, (out, said)
    _, said = cli("run", "cli AGENT", "--input", tool_call("calculator", {}), expect=1)
    assert "invalid_tool_arguments" in said, said
    out, _ = cli("run", "CLI agent", "--text", "hello", "--json")
    assert json.loads(out)["output"] == {"answer": '{"text":"hello"}'}
    _, said = cli("run", "Missing agent", "--text", "x", expect=2)
    assert "No agent is named" in said
    cli("whoami", token="not-a-token", expect=3)

    # An approval: submitted without waiting, approved by a reviewer from the CLI, then watched to the end.
    report = tool_call("save_report", {"title": "CLI report", "sections": ["Done."]})
    run_id = cli("run", "CLI agent", "--input", report, "--no-wait")[0].strip()
    wait_for(lambda: any(a["run_id"] == run_id for a in json.loads(cli("approvals", "--json", token=reviewer)[0])),
             "Expected the CLI run to wait for approval")
    pending, = [a for a in json.loads(cli("approvals", "--json", token=reviewer)[0]) if a["run_id"] == run_id]
    out, _ = cli("approvals", token=reviewer)
    assert pending["id"][:8] in out and "save_report" in out
    _, said = cli("approve", pending["id"][:8], "--reason", "Checked in the CLI", token=reviewer)
    assert "save_report approved" in said, said
    out, _ = cli("watch", run_id[:8], "--timeout", "60")
    assert out.strip(), out
    out, _ = cli("show", run_id[:8], "--steps")
    assert "SUCCEEDED" in out and "save_report" in out, out
    assert call("/approvals/" + pending["id"])["reason"] == "Checked in the CLI"

    # Cancelling a run that waits for a reviewer.
    waiting = cli("run", "CLI agent", "--input", report, "--no-wait")[0].strip()
    wait_for(lambda: call("/runs/" + waiting)["status"] == "WAITING_FOR_APPROVAL", "Expected a waiting run")
    _, said = cli("cancel", waiting)
    assert "cancelled" in said, said
    out, _ = cli("runs", "--agent", "CLI agent", "--status", "cancelled")
    assert waiting[:8] in out, out

    # Webhooks from the CLI, delivered to the receiver in the test network.
    secret, _ = cli("webhooks", "add", "http://hooks.fixture.internal:9100/ok", "--event", "run.succeeded",
                    "--description", "CLI hook", token=admin)
    assert secret.strip().startswith("whsec_")
    hook, = [w for w in json.loads(cli("webhooks", "list", "--json", token=admin)[0]) if w["description"] == "CLI hook"]
    cli("webhooks", "test", hook["id"][:8], token=admin)
    wait_for(lambda: json.loads(cli("webhooks", "deliveries", hook["id"][:8], "--json", token=admin)[0])[0]["status"]
             == "delivered", "Expected the CLI's test delivery")
    rotated, said = cli("webhooks", "rotate", hook["id"][:8], "--now", token=admin)
    assert rotated.strip().startswith("whsec_") and rotated != secret and "shown once" in said
    cli("webhooks", "remove", hook["id"][:8], token=admin)
    call("/webhooks/" + hook["id"], token=admin, expected=404)
    cli("webhooks", "list", token=developer, expect=3)

    # Schedules from the CLI: preview, add, run now, show, pause, resume and remove.
    out, _ = cli("schedules", "preview", "0 9 * * 1-5", "--tz", "Asia/Kolkata")
    assert out.startswith("Weekdays at 09:00 (Asia/Kolkata)") and len(out.splitlines()) == 6, out
    out, _ = cli("schedules", "add", "CLI digest", "--agent", "CLI agent", "--cron", "0 6 29 2 *", "--text", "digest")
    assert "CLI digest" in out and "newest published" in out, out
    run_id = cli("schedules", "run", "cli digest")[0].strip()
    wait_for(lambda: call("/runs/" + run_id)["status"] == "SUCCEEDED", "Expected the CLI's scheduled run")
    assert call("/runs/" + run_id)["schedule_name"] == "CLI digest"
    out, _ = cli("schedules", "show", "CLI digest")
    assert f"run now  started {run_id[:8]}" in out, out
    _, said = cli("schedules", "pause", "CLI digest")
    listed = {s["name"]: s for s in json.loads(cli("schedules", "list", "--json")[0])}
    assert "is paused" in said and listed["CLI digest"]["next_run_at"] is None, (said, listed)
    cli("schedules", "resume", "CLI digest")
    cli("schedules", "remove", "CLI digest")
    cli("schedules", "show", "CLI digest", expect=2)

    # Pausing and resuming a run that has not started yet.
    compose("stop", "worker")
    later = cli("run", "CLI agent", "--text", "later", "--no-wait")[0].strip()
    _, said = cli("pause", later[:8])
    assert "is paused" in said and call("/runs/" + later)["status"] == "PAUSED", said
    out, _ = cli("runs", "--status", "paused")
    assert later[:8] in out, out
    _, said = cli("resume", later[:8])
    assert "is queued" in said, said
    compose("start", "worker")
    wait_for(lambda: call("/runs/" + later)["status"] == "SUCCEEDED", "Expected the resumed run to finish")

    # The budget: every member reads it, administrators set and remove it.
    out, _ = cli("budget")
    assert "Budget      none" in out, out
    cli("budget", "set", "250", token=developer, expect=3)
    out, _ = cli("budget", "set", "250", "--alert", "50", "--alert", "90", token=admin)
    assert "of $250.00" in out and "50%, 90%, the limit" in out and "alert only" in out, out
    status = json.loads(cli("budget", "set", "300", "--stop", "--json", token=admin)[0])
    assert (status["budget"]["alert_thresholds"], status["budget"]["enforcement"]) == ([50, 90], "block"), status
    assert json.loads(cli("budget", "--json")[0])["budget"]["monthly_limit_usd"] == "300"
    _, said = cli("budget", "remove", token=admin)
    assert "Removed the budget" in said and call("/budget")["budget"] is None
    compose("stop", "worker", "publisher")
    print("CLI checks passed: login and saved credentials, agents, waiting runs with answers and exit codes, "
          "approvals, watch, show, cancel, webhook management, schedules, pausing runs and the budget.", flush=True)
