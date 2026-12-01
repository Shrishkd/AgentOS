"""The agentos command against a scripted API server."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from agentos_cli import config
from agentos_cli.commands import main

TENANT = "11111111-1111-4111-8111-111111111111"
AGENT = {"id": "22222222-2222-4222-8222-222222222222", "name": "Support triage", "description": "",
         "created_at": "2026-11-30T09:00:00Z"}
VERSIONS = [{"id": "33333333-3333-4333-8333-333333333331", "number": 1, "state": "PUBLISHED", "provider": "mock",
             "model": "deterministic"},
            {"id": "33333333-3333-4333-8333-333333333332", "number": 2, "state": "PUBLISHED", "provider": "mock",
             "model": "deterministic"},
            {"id": "33333333-3333-4333-8333-333333333333", "number": 3, "state": "DRAFT", "provider": "mock",
             "model": "deterministic"}]
RUN_ID = "44444444-4444-4444-8444-444444444444"


def run(status, **extra):
    return {"id": RUN_ID, "agent_version_id": VERSIONS[1]["id"], "agent_name": "Support triage", "status": status,
            "created_at": "2026-11-30T09:00:00Z", "updated_at": "2026-11-30T09:00:02Z", "input": {"text": "hi"},
            "output": None, "failure_reason": None, **extra}


class Api:
    """A scripted server: routes map (method, path) to a status and JSON body, or to SSE events."""

    def __init__(self):
        self.routes, self.seen = {}, []

    def route(self, method, path, body, status=200):
        self.routes[(method, f"/v1/tenants/{TENANT}{path}")] = (status, body)


@pytest.fixture
def api(tmp_path, monkeypatch):
    fake = Api()

    class Handler(BaseHTTPRequestHandler):
        def handle_one(self, method):
            parts = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            fake.seen.append((method, parts.path, parse_qs(parts.query), body, self.headers))
            status, answer = fake.routes.get((method, parts.path), (404, {"error": {"code": "not_found",
                                                                                     "message": "Resource not found."}}))
            if callable(answer):
                status, answer = answer(body)
            if isinstance(answer, list) and answer and isinstance(answer[0], str):
                # Server-sent events: each string is one event's data.
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for data in answer:
                    self.wfile.write(f"id: 1\nevent: run.state\ndata: {data}\n\n".encode())
                return
            raw = b"" if answer is None else json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self.handle_one("GET")

        def do_POST(self):
            self.handle_one("POST")

        def do_DELETE(self):
            self.handle_one("DELETE")

        def do_PUT(self):
            self.handle_one("PUT")

        def do_PATCH(self):
            self.handle_one("PATCH")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("AGENTOS_CONFIG", str(tmp_path / "cli.json"))
    monkeypatch.setenv("AGENTOS_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("AGENTOS_TENANT", TENANT)
    monkeypatch.setenv("AGENTOS_TOKEN", "header.eyJleHAiOjQxMDI0NDQ4MDB9.signature")
    fake.route("GET", "/workspace", {"slug": "first", "role": "admin", "concurrency_limit": 4, "pending_limit": 100,
                                      "submissions_per_minute": 60})
    fake.route("GET", "/agents", {"items": [AGENT], "next_cursor": None})
    fake.route("GET", f"/agents/{AGENT['id']}", AGENT)
    fake.route("GET", f"/agents/{AGENT['id']}/versions", {"items": VERSIONS, "next_cursor": None})
    yield fake
    server.shutdown()
    server.server_close()


def state(status, seq=3):
    return json.dumps({"seq": seq, "kind": "run.state", "created_at": "2026-11-30T09:00:01Z",
                       "payload": {"status": status}})


def test_run_uses_the_newest_published_version_and_prints_the_answer(api, capsys):
    api.route("POST", "/runs", run("QUEUED", revision=2), 201)
    api.route("GET", f"/runs/{RUN_ID}/events", [state("RUNNING", 3), state("SUCCEEDED", 4)])
    api.route("GET", f"/runs/{RUN_ID}", run("SUCCEEDED", output={"answer": "Routed to billing."}))
    assert main(["run", "Support triage", "--text", "hi"]) == 0
    out, err = capsys.readouterr()
    assert out == "Routed to billing.\n"
    assert "Support triage v2" in err and "running" in err and "succeeded" in err
    # History the submission already reported is not replayed.
    assert [s[4]["Last-Event-ID"] for s in api.seen if s[1].endswith("/events")] == ["2"]
    submitted = next(s for s in api.seen if s[0] == "POST")
    assert submitted[3] == {"agent_version_id": VERSIONS[1]["id"], "input": {"text": "hi"}, "priority": 0}
    assert submitted[4]["Idempotency-Key"] and submitted[4]["Authorization"].startswith("Bearer header.")


def test_names_match_without_case_and_suggest_near_names(api, capsys):
    api.route("POST", "/runs", run("QUEUED"), 201)
    assert main(["run", "support TRIAGE", "--input", '{"ticket": 7}', "--no-wait"]) == 0
    assert capsys.readouterr().out == RUN_ID + "\n"
    assert main(["run", "triage", "--text", "hi"]) == 2
    assert "Did you mean: Support triage?" in capsys.readouterr().err


def test_failed_runs_exit_1_with_the_reason(api, capsys):
    api.route("POST", "/runs", run("QUEUED"), 201)
    api.route("GET", f"/runs/{RUN_ID}/events", [state("FAILED", 4)])
    api.route("GET", f"/runs/{RUN_ID}", run("FAILED", failure_reason="tool_timeout"))
    assert main(["run", AGENT["id"], "--text", "hi"]) == 1
    assert "ended failed: tool_timeout" in capsys.readouterr().err


def test_structured_output_prints_as_json(api, capsys):
    api.route("POST", "/runs", run("QUEUED"), 201)
    api.route("GET", f"/runs/{RUN_ID}/events", [state("SUCCEEDED", 4)])
    api.route("GET", f"/runs/{RUN_ID}", run("SUCCEEDED", output={"value": 42}))
    assert main(["run", "Support triage", "--text", "6*7"]) == 0
    assert json.loads(capsys.readouterr().out) == {"value": 42}


def test_a_run_waiting_for_approval_says_how_to_approve(api, capsys):
    approval = {"id": "55555555-5555-4555-8555-555555555555", "run_id": RUN_ID, "tool_name": "save_report",
                "risk": "high", "status": "pending", "action_digest": "a" * 64, "arguments": {"title": "Q4"},
                "expires_at": "2026-11-30T10:00:00Z"}
    api.route("POST", "/runs", run("QUEUED"), 201)
    api.route("GET", f"/runs/{RUN_ID}/events", [state("WAITING_FOR_APPROVAL", 4), state("SUCCEEDED", 6)])
    api.route("GET", f"/runs/{RUN_ID}", run("SUCCEEDED", output={"answer": "Saved."}))
    api.route("GET", "/approvals", {"items": [approval], "next_cursor": None})
    assert main(["run", "Support triage", "--text", "save"]) == 0
    assert f"Approve with: agentos approve {approval['id']}" in capsys.readouterr().err

    def decided(body):
        assert body == {"decision": "approve", "action_digest": "a" * 64, "reason": "Looks right"}
        return 200, {**approval, "status": "approved"}
    api.route("POST", f"/approvals/{approval['id']}/decision", decided)
    assert main(["approve", "5555", "--reason", "Looks right"]) == 0
    assert "save_report approved" in capsys.readouterr().err


def test_waiting_stops_at_the_timeout(api, capsys):
    api.route("POST", "/runs", run("QUEUED"), 201)
    # The stream ends early, as behind a proxy that cuts long requests: the CLI resumes until the timeout.
    api.route("GET", f"/runs/{RUN_ID}/events", [state("RUNNING", 3)])
    api.route("GET", f"/runs/{RUN_ID}", run("RUNNING"))
    assert main(["run", "Support triage", "--text", "hi", "--timeout", "1.5"]) == 4
    assert f"agentos watch {RUN_ID}" in capsys.readouterr().err
    resumed = [s[4].get("Last-Event-ID") for s in api.seen if s[1].endswith("/events")]
    assert resumed[0] == "0" and set(resumed[1:]) == {"3"}


def test_usage_and_api_errors_have_their_own_exit_codes(api, capsys, monkeypatch):
    assert main(["run", "Support triage"]) == 2
    assert "exactly one of --text" in capsys.readouterr().err
    assert main(["run", "Support triage", "--input", "[1]"]) == 2
    api.route("GET", "/workspace", {"error": {"code": "unauthorized", "message": "A valid access token is required."}},
              401)
    assert main(["whoami"]) == 3
    assert "Log in again" in capsys.readouterr().err
    monkeypatch.setenv("AGENTOS_URL", "http://127.0.0.1:9")
    assert main(["agents"]) == 3
    assert "Cannot reach AgentOS" in capsys.readouterr().err


def test_login_checks_the_token_and_saves_a_private_file(api, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("header.eyJleHAiOjQxMDI0NDQ4MDB9.signature\n"))
    monkeypatch.delenv("AGENTOS_TOKEN")
    assert main(["login", "--tenant", TENANT, "--token-stdin"]) == 0
    assert "Logged in to first as admin" in capsys.readouterr().err
    saved = json.loads(config.config_path().read_text())
    assert saved["tenant"] == TENANT and saved["token"].startswith("header.")
    if os.name != "nt":
        assert config.config_path().stat().st_mode & 0o777 == 0o600
    assert main(["logout"]) == 0 and not config.config_path().exists()
    assert main(["login", "--tenant", "first"]) == 2


def test_flags_win_over_environment_and_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTOS_CONFIG", str(tmp_path / "cli.json"))
    for name in ("AGENTOS_URL", "AGENTOS_TENANT", "AGENTOS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    config.save(config.Profile("http://saved:8080", "saved-tenant", "saved-token"))
    assert config.load() == config.Profile("http://saved:8080", "saved-tenant", "saved-token")
    monkeypatch.setenv("AGENTOS_TENANT", "env-tenant")
    assert config.load().tenant == "env-tenant"
    assert config.load(url="http://flag:1", tenant="flag-tenant") == config.Profile("http://flag:1", "flag-tenant",
                                                                                  "saved-token")
    assert config.token_expiry("x.eyJleHAiOjQxMDI0NDQ4MDB9.y").year == 2100
    assert config.token_expiry("not a token") is None


def test_webhooks_add_prints_the_secret_once_on_standard_output(api, capsys):
    def created(body):
        assert body == {"url": "https://hooks.example.com/ci", "events": ["run.failed"], "description": "CI",
                        "include_output": False}
        return 201, {"id": "66666666-6666-4666-8666-666666666666", "events": body["events"], "secret": "whsec_abc"}
    api.route("POST", "/webhooks", created)
    assert main(["webhooks", "add", "https://hooks.example.com/ci", "--event", "run.failed", "--description", "CI"]) == 0
    out, err = capsys.readouterr()
    assert out == "whsec_abc\n" and "shown once" in err


def test_runs_lists_a_table(api, capsys):
    api.route("GET", "/runs", {"items": [run("SUCCEEDED"), run("FAILED", failure_reason="tool_timeout")],
                               "next_cursor": None})
    assert main(["runs", "--status", "failed"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["RUN", "AGENT", "STATUS", "STARTED", "DURATION", "FAILURE"]
    assert "44444444" in out[1] and "tool_timeout" in out[2]
    query = [s[2] for s in api.seen if s[1].endswith("/runs")][-1]
    assert query["status"] == ["FAILED"] and query["limit"] == ["20"]


def budget_status(budget=None, spent="12.5", alerts=()):
    return {"budget": budget, "period_start": "2026-12-01T00:00:00Z", "period_end": "2027-01-01T00:00:00Z",
            "spent_usd": spent, "unconfirmed_usd": "0", "in_flight_usd": "0", "unpriced_calls": 0,
            "remaining_usd": None if budget is None else "37.5", "exhausted": False, "blocking": False,
            "days": [], "alerts": list(alerts)}


def test_budget_shows_spending_against_the_limit(api, capsys):
    api.route("GET", "/budget", budget_status())
    assert main(["budget"]) == 0
    out = capsys.readouterr().out
    assert "December 2026 (UTC), resets Jan 01" in out and "$12.50" in out and "agentos budget set" in out
    settings = {"monthly_limit_usd": "50", "alert_thresholds": [50, 80], "enforcement": "block",
                "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z", "updated_by": TENANT}
    alert = {"id": "a", "threshold_percent": 50, "limit_usd": "50", "spent_usd": "0.00002",
             "enforcement": "block", "created_at": "2026-12-02T09:00:00Z"}
    api.route("GET", "/budget", budget_status(settings, alerts=[alert]))
    assert main(["budget", "show"]) == 0
    out = capsys.readouterr().out
    assert "$12.50 of $50.00 (25%)  [######------------------]" in out
    assert "50%, 80%, the limit" in out and "stop real-model spending" in out
    assert "50% reached: $0.00002 of $50.00" in out
    assert main(["budget", "--json"]) == 0 and json.loads(capsys.readouterr().out)["budget"] == settings


def test_budget_set_keeps_what_is_not_given(api, capsys):
    current = {"monthly_limit_usd": "50", "alert_thresholds": [75], "enforcement": "block",
               "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z", "updated_by": TENANT}
    api.route("GET", "/budget", budget_status(current))
    sent = []

    def saved(body):
        sent.append(body)
        return 200, budget_status({**current, **body})
    api.route("PUT", "/budget", saved)
    assert main(["budget", "set", "80.5"]) == 0
    assert main(["budget", "set", "0.0001", "--alert", "50", "--alert", "90", "--notify"]) == 0
    assert main(["budget", "set", "10", "--no-alerts", "--stop"]) == 0
    assert sent == [{"monthly_limit_usd": "80.5", "alert_thresholds": [75], "enforcement": "block"},
                    {"monthly_limit_usd": "0.0001", "alert_thresholds": [50, 90], "enforcement": "notify"},
                    {"monthly_limit_usd": "10", "alert_thresholds": [], "enforcement": "block"}]
    capsys.readouterr()
    assert main(["budget", "set", "fifty"]) == 2
    assert "not an amount in dollars" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stopped:
        main(["budget", "set", "5", "--stop", "--notify"])
    assert stopped.value.code == 2


def test_budget_remove_is_calm_when_none_is_set(api, capsys):
    api.route("DELETE", "/budget", None, 204)
    assert main(["budget", "remove"]) == 0
    assert "Removed the budget" in capsys.readouterr().err
    api.route("DELETE", "/budget", {"error": {"code": "not_found", "message": "Resource not found."}}, 404)
    assert main(["budget", "remove"]) == 0
    assert "No budget is set" in capsys.readouterr().err


def test_pause_and_resume_say_what_happens_next(api, capsys):
    api.route("GET", f"/runs/{RUN_ID}", run("RUNNING"))
    api.route("POST", f"/runs/{RUN_ID}/pause", run("PAUSE_REQUESTED"), 202)
    assert main(["pause", RUN_ID]) == 0
    assert "pauses after its current step" in capsys.readouterr().err
    api.route("POST", f"/runs/{RUN_ID}/resume", run("QUEUED"))
    assert main(["resume", RUN_ID]) == 0
    assert "is queued. Follow it with: agentos watch 44444444" in capsys.readouterr().err


SCHEDULE = {"id": "77777777-7777-4777-8777-777777777777", "name": "Morning digest", "agent_id": AGENT["id"],
            "agent_name": "Support triage", "agent_version_id": None, "agent_version_number": None,
            "cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata", "description": "Weekdays at 09:00", "input": {},
            "priority": 0, "overlap": "skip", "enabled": True, "next_run_at": "2026-12-07T03:30:00Z",
            "last_fire": {"scheduled_for": "2026-12-04T03:30:00Z", "manual": False, "outcome": "skipped",
                          "reason": "overlap", "run_id": None, "run_status": None, "created_at": "2026-12-04T03:30:01Z"}}


def test_schedules_add_list_and_pause(api, capsys):
    def created(body):
        assert body == {"name": "Morning digest", "agent_id": AGENT["id"], "cron": "0 9 * * 1-5",
                        "timezone": "Asia/Kolkata", "input": {"text": "Summarize"}, "overlap": "skip",
                        "enabled": True}
        return 201, SCHEDULE
    api.route("POST", "/schedules", created)
    assert main(["schedules", "add", "Morning digest", "--agent", "Support triage", "--cron", "0 9 * * 1-5",
                 "--tz", "Asia/Kolkata", "--text", "Summarize"]) == 0
    out = capsys.readouterr().out
    assert "Weekdays at 09:00, Asia/Kolkata  [0 9 * * 1-5]" in out and "newest published" in out
    assert "skipped: the previous run was still active" in out
    api.route("GET", "/schedules", {"items": [SCHEDULE], "next_cursor": None})
    assert main(["schedules", "list"]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert rows[0].split()[:3] == ["SCHEDULE", "WHEN", "ZONE"] and "77777777" in rows[1]

    def paused(body):
        assert body == {"enabled": False}
        return 200, {**SCHEDULE, "enabled": False, "next_run_at": None}
    api.route("PATCH", f"/schedules/{SCHEDULE['id']}", paused)
    assert main(["schedules", "pause", "morning DIGEST"]) == 0
    out, err = capsys.readouterr()
    assert "is paused" in err and "Next run    paused" in out
    assert main(["schedules", "pause", "Evening digest"]) == 2


def test_schedule_preview_prints_the_next_times(api, capsys):
    api.route("GET", "/schedules/preview", {"cron": "*/15 * * * *", "timezone": "UTC", "description": "Every 15 minutes",
                                            "next_runs": ["2026-12-01T10:15:00Z", "2026-12-01T10:30:00Z"]})
    assert main(["schedules", "preview", "*/15 * * * *"]) == 0
    assert capsys.readouterr().out.startswith("Every 15 minutes (UTC)\n")
    query = [s[2] for s in api.seen if s[1].endswith("/schedules/preview")][-1]
    assert query == {"cron": ["*/15 * * * *"], "timezone": ["UTC"]}


ROUTE_ID = "66666666-6666-4666-8666-666666666666"


def route(status, **extra):
    return {"id": ROUTE_ID, "status": status, "prompt": "my printer is on fire", "priority": 0, "method": None,
            "agent_id": None, "agent_name": None, "agent_version_id": None, "agent_version_number": None,
            "run_id": None, "run_status": None, "reason": None, "failure": None, "candidates": [], "model": None,
            **extra}


ROUTED = route("routed", method="model", model="gpt-test", agent_id=AGENT["id"], agent_name="Support triage",
               agent_version_id=VERSIONS[1]["id"], agent_version_number=2, run_id=RUN_ID,
               reason="It triages support requests.")


def test_ask_lets_the_router_choose_and_prints_the_answer(api, capsys):
    api.route("POST", "/routes", route("pending"), 202)
    api.route("GET", f"/routes/{ROUTE_ID}", ROUTED)
    api.route("GET", f"/runs/{RUN_ID}/events", [state("SUCCEEDED", 4)])
    runs = iter([run("QUEUED", revision=2), run("SUCCEEDED", output={"answer": "Unplug it."})])
    api.route("GET", f"/runs/{RUN_ID}", lambda _: (200, next(runs)))
    # Words need no quotes.
    assert main(["ask", "my", "printer", "is", "on", "fire"]) == 0
    out, err = capsys.readouterr()
    assert out == "Unplug it.\n"
    assert "Routed to Support triage v2 by the model gpt-test: It triages support requests." in err
    asked = next(s for s in api.seen if s[0] == "POST")
    assert asked[3] == {"prompt": "my printer is on fire", "priority": 0} and asked[4]["Idempotency-Key"]


def test_ask_exits_1_when_no_agent_fits(api, capsys):
    api.route("POST", "/routes", route("unmatched", method="model", reason="Nobody fixes printers."), 202)
    assert main(["ask", "my printer is on fire"]) == 1
    assert "No agent fits the request: Nobody fixes printers." in capsys.readouterr().err
    api.route("POST", "/routes", route("failed", method="keywords", failure="quota_exceeded"), 202)
    assert main(["ask", "my printer is on fire", "--json"]) == 1
    out, err = capsys.readouterr()
    assert json.loads(out)["route"]["failure"] == "quota_exceeded" and "No run started: quota_exceeded" in err


def test_ask_can_return_once_an_agent_is_chosen(api, capsys):
    api.route("POST", "/routes", ROUTED, 202)
    api.route("GET", f"/runs/{RUN_ID}", run("QUEUED"))
    assert main(["ask", "printer fire", "--no-wait", "--key", "abc", "--priority", "3"]) == 0
    assert capsys.readouterr().out == RUN_ID + "\n"
    asked = next(s for s in api.seen if s[0] == "POST")
    assert asked[3]["priority"] == 3 and asked[4]["Idempotency-Key"] == "abc"


def test_a_token_that_expires_on_another_day_shows_the_date(api, capsys):
    assert main(["whoami"]) == 0
    # The test token expires in the year 2100.
    assert __import__("re").search(r"Token +expires at [A-Z][a-z]{2} \d\d \d\d:\d\d", capsys.readouterr().out)


def test_listen_replaces_a_webhook_an_earlier_listener_left_behind(api, capsys, monkeypatch):
    from agentos_cli import commands
    hook = {"id": "77777777-7777-4777-8777-777777777777", "secret": "whsec_" + "A" * 43}
    endpoint = "http://host.docker.internal:0/"
    description = "agentos listen on " + __import__("socket").gethostname()
    leftover = {"id": "88888888-8888-4888-8888-888888888888", "url": endpoint, "description": description}
    elsewhere = {"id": "99999999-9999-4999-8999-999999999999", "url": "http://host.docker.internal:9/",
                 "description": description}
    api.route("POST", "/webhooks", hook, 201)
    api.route("GET", "/webhooks", {"items": [{**hook, "url": endpoint, "description": description}, leftover,
                                             elsewhere], "next_cursor": None})
    for item in (hook, leftover):
        api.route("DELETE", f"/webhooks/{item['id']}", None, 204)

    def stop(self, poll_interval=0.5):
        raise KeyboardInterrupt
    monkeypatch.setattr(commands.Receiver, "serve_forever", stop)
    assert main(["listen", "--port", "0", "--no-test"]) == 0
    deleted = [s[1].rsplit("/", 1)[1] for s in api.seen if s[0] == "DELETE"]
    assert deleted == [leftover["id"], hook["id"]]
    assert "left behind by an earlier listener" in capsys.readouterr().err
