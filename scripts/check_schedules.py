"""Exercise scheduled runs and pausing runs through the real API and worker pool.

Instead of waiting for the clock, the checks move a schedule's next time to now with SQL. Workers fire
due schedules in their maintenance pass, every two seconds. The schedules' own times are far away, so
none fires by itself during the checks.
"""
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import shutil
import subprocess
from time import sleep
from urllib.parse import quote
from urllib.request import Request, urlopen
from uuid import uuid4

from check_registry import request_json
from check_workers import wait_for

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"}
LEAP_DAY = "0 6 29 2 *"


def check_schedules(base, run_path, developer, compose, sql, browser=False):
    root = run_path.split("/runs/")[0]
    tenant = root.rsplit("/", 1)[1]

    def identity(subject, role):
        compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant", "first", "--subject", subject,
                "--role", role, capture=True)
        return compose("run", "--rm", "--no-deps", "-T", "operator", "token", "--subject", subject, capture=True)

    viewer = identity("schedule-viewer", "viewer")
    admin = identity("schedule-admin", "admin")

    def call(path, method="GET", body=None, token=developer, expected=200):
        status, data, _ = request_json(base + root + path, method, body, token, str(uuid4()))
        assert status == expected, (path, status, data)
        return data

    def delete(path, expected=204):
        try:
            with urlopen(Request(base + root + path, method="DELETE", headers={"Authorization": "Bearer " + developer}),
                         timeout=15) as reply:
                assert reply.status == expected
        except Exception as error:  # urllib raises for 4xx answers
            assert getattr(error, "code", None) == expected, error

    def run(run_id):
        return call("/runs/" + run_id)

    def settled(run_id, states=TERMINAL):
        wait_for(lambda: run(run_id)["status"] in states, f"Run {run_id} did not reach {states}")
        return run(run_id)

    def fires(schedule):
        return call(f"/schedules/{schedule['id']}/fires")["items"]

    def due(schedule, late="0 seconds"):
        sql(f"UPDATE schedules SET next_run_at=clock_timestamp()-interval '{late}' WHERE id='{schedule['id']}'")

    def fired(schedule, count):
        wait_for(lambda: len(fires(schedule)) == count, f"Expected {count} fires of {schedule['name']}")
        return fires(schedule)[0]

    def schedule(name, agent, cron=LEAP_DAY, **extra):
        return call("/schedules", "POST", {"name": name, "agent_id": agent, "cron": cron, **extra}, expected=201)

    def publish(agent, provider, tools=(), **limits):
        versions = f"/agents/{agent}/versions"
        version = call(versions, "POST", {"instructions": "Answer briefly.", "provider": provider,
                       "model": "deterministic" if provider == "mock" else "fixture-model",
                       "tool_version_ids": list(tools), "limits": {"max_steps": 64, "max_tokens": 200000,
                                                                   "timeout_seconds": 240, **limits}}, expected=201)
        call(f"{versions}/{version['id']}/publish", "POST")
        return version["id"]

    # The preview explains an expression and its next times, so a schedule can be checked before saving.
    preview = call("/schedules/preview?cron=" + quote("0 9 * * 1-5") + "&timezone=Asia/Kolkata", token=viewer)
    assert preview["description"] == "Weekdays at 09:00" and len(preview["next_runs"]) == 5, preview
    for moment in map(datetime.fromisoformat, preview["next_runs"]):
        assert (moment.hour, moment.minute, moment.weekday() < 5) == (3, 30, True), moment
    call("/schedules/preview?cron=" + quote("0 9 * *"), token=viewer, expected=422)
    call("/schedules/preview?cron=" + quote("0 9 * * *") + "&timezone=Mars/Base", token=viewer, expected=422)

    tool = compose("run", "--rm", "--no-deps", "-T", "operator", "install-text-length", "--tenant", "first",
                   capture=True)
    report_tool = call("/tools", "POST", {"name": "save_report"}, admin)["id"]
    digest = call("/agents", "POST", {"name": "Scheduled digest"}, expected=201)["id"]
    reports = call("/agents", "POST", {"name": "Scheduled report"}, expected=201)["id"]
    echo = publish(digest, "mock")
    report = publish(reports, "mock", [report_tool])
    long_run = publish(reports, "openai-compatible", [tool])
    draft = call(f"/agents/{digest}/versions", "POST", {"instructions": "Not yet.", "provider": "mock",
                 "model": "deterministic", "limits": {"max_steps": 2, "max_tokens": 1000, "timeout_seconds": 30}},
                 expected=201)["id"]

    # Only developers and administrators change schedules, and only to valid, runnable ones.
    body = {"name": "Leap day digest", "agent_id": digest, "cron": LEAP_DAY, "input": {"text": "scheduled"}}
    call("/schedules", "POST", body, viewer, 403)
    for wrong in ({"cron": "0 25 * * *"}, {"timezone": "Asia/Mumbai"}, {"cron": "0 0 31 2 *"},
                  {"agent_version_id": draft}, {"agent_version_id": report}):
        call("/schedules", "POST", {**body, **wrong}, expected=422)
    hourly = call("/schedules", "POST", body, expected=201)
    assert (hourly["description"], hourly["agent_name"], hourly["agent_version_id"], hourly["timezone"]) == (
        "Every year on 29 February at 06:00", "Scheduled digest", None, "UTC"), hourly
    upcoming = datetime.fromisoformat(hourly["next_run_at"])
    assert upcoming > datetime.now(UTC) and (upcoming.month, upcoming.day, upcoming.hour) == (2, 29, 6), hourly
    call("/schedules", "POST", body, expected=409)
    assert hourly["id"] in {s["id"] for s in call("/schedules", token=viewer)["items"]}

    compose("start", "worker", "publisher")
    # A due time starts one run, submitted as the member who saved the schedule and linked to it.
    due(hourly)
    first = fired(hourly, 1)
    assert (first["outcome"], first["manual"], first["reason"]) == ("started", False, None), first
    started = settled(first["run_id"])
    assert started["status"] == "SUCCEEDED" and started["input"] == {"text": "scheduled"}, started
    assert (started["schedule_id"], started["schedule_name"]) == (hourly["id"], "Leap day digest")
    assert started["agent_version_id"] == echo and started["submitter_id"] == hourly["updated_by"]
    key = sql(f"SELECT submission_key FROM runs WHERE id='{started['id']}'")
    assert key.startswith(f"schedule:{hourly['id']}:20"), key
    moved = call(f"/schedules/{hourly['id']}")
    assert datetime.fromisoformat(moved["next_run_at"]) > datetime.now(UTC) and moved["last_fire"]["run_id"] == \
        started["id"], moved

    # While a run waits for a reviewer, the next time is skipped unless overlap is allowed.
    review = schedule("Weekly report", reports, "0 9 * * 1", timezone="Europe/Berlin", agent_version_id=report,
                      input={"tool_call": {"name": "save_report", "arguments": {"title": "Weekly",
                                                                                "sections": ["Done."]}}})
    assert review["description"] == "Mondays at 09:00" and review["agent_version_number"] == 1
    due(review)
    waiting = settled(fired(review, 1)["run_id"], {"WAITING_FOR_APPROVAL"})
    due(review)
    skipped = fired(review, 2)
    assert (skipped["outcome"], skipped["reason"], skipped["run_id"]) == ("skipped", "overlap", None), skipped
    call(f"/schedules/{review['id']}", "PATCH", {"overlap": "allow"})
    due(review)
    second = settled(fired(review, 3)["run_id"], {"WAITING_FOR_APPROVAL"})
    # A run waiting for a reviewer is already stopped, so it cannot be paused.
    status, data, _ = request_json(f"{base}{root}/runs/{waiting['id']}/pause", "POST", None, developer)
    assert status == 409 and data["error"]["code"] == "run_not_pausable", data
    for parked in (waiting, second):
        call(f"/runs/{parked['id']}/cancel", "POST")

    # A time more than an hour late is recorded as missed, and the schedule continues from now.
    due(hourly, "2 hours")
    missed = fired(hourly, 2)
    assert (missed["outcome"], missed["run_id"]) == ("missed", None), missed
    assert datetime.fromisoformat(call(f"/schedules/{hourly['id']}")["next_run_at"]) > datetime.now(UTC)

    # A pinned version that is no longer published skips its times, and Run now refuses it.
    call(f"/agents/{reports}/versions/{report}/deactivate", "POST")
    due(review)
    gone = fired(review, 4)
    assert (gone["outcome"], gone["reason"]) == ("skipped", "version_unavailable"), gone
    call(f"/schedules/{review['id']}/run", "POST", expected=409)
    # Pausing a schedule clears its next time. Resuming continues from now.
    paused = call(f"/schedules/{hourly['id']}", "PATCH", {"enabled": False})
    assert paused["enabled"] is False and paused["next_run_at"] is None, paused
    resumed = call(f"/schedules/{hourly['id']}", "PATCH", {"enabled": True, "cron": "30 4 * * 0"})
    assert resumed["description"] == "Sundays at 04:30" and datetime.fromisoformat(resumed["next_run_at"]) > \
        datetime.now(UTC), resumed

    # Run now starts one run at once without moving the schedule.
    now_run = call(f"/schedules/{hourly['id']}/run", "POST", expected=201)
    assert now_run["schedule_id"] == hourly["id"] and settled(now_run["id"])["status"] == "SUCCEEDED"
    assert fires(hourly)[0]["manual"] is True and fires(hourly)[0]["run_id"] == now_run["id"]
    assert call(f"/schedules/{hourly['id']}")["next_run_at"] == resumed["next_run_at"]
    call(f"/schedules/{hourly['id']}/run", "POST", token=viewer, expected=403)

    # A queued run pauses at once and never starts until it is resumed.
    compose("stop", "worker")
    queued = call("/runs", "POST", {"agent_version_id": echo, "input": {"text": "later"}}, expected=201)
    assert call(f"/runs/{queued['id']}/pause", "POST")["status"] == "PAUSED"
    call(f"/runs/{queued['id']}/pause", "POST", token=viewer, expected=403)
    compose("start", "worker")
    sleep(4)
    assert run(queued["id"])["status"] == "PAUSED"
    assert call(f"/runs/{queued['id']}/resume", "POST")["status"] == "QUEUED"
    assert settled(queued["id"])["status"] == "SUCCEEDED"
    history = [e["payload"]["status"] for e in call(f"/runs/{queued['id']}/events") if e["kind"] == "run.state"]
    assert history == ["CREATED", "QUEUED", "PAUSED", "QUEUED", "RUNNING", "SUCCEEDED"], history
    call(f"/runs/{queued['id']}/resume", "POST", expected=409)
    call(f"/runs/{queued['id']}/pause", "POST", expected=409)

    # A running run finishes its current step, pauses at the next boundary and resumes from its checkpoint.
    long = call("/runs", "POST", {"agent_version_id": long_run, "input": {"mode": "long"}}, expected=201)
    wait_for(lambda: len(call(f"/runs/{long['id']}/checkpoints")) >= 4, "The long run made no progress")
    status, data, _ = request_json(f"{base}{root}/runs/{long['id']}/pause", "POST", None, developer, None)
    assert status == 202 and data["status"] == "PAUSE_REQUESTED", (status, data)
    settled(long["id"], {"PAUSED"})
    kept = call(f"/runs/{long['id']}/checkpoints")
    steps = call(f"/runs/{long['id']}/steps")
    assert all(s["status"] == "completed" for s in steps) and len(steps) == len(kept), (steps, kept)
    assert call(f"/runs/{long['id']}/attempts")[-1]["outcome"] == "PAUSED"
    sleep(3)
    assert run(long["id"])["status"] == "PAUSED" and len(call(f"/runs/{long['id']}/checkpoints")) == len(kept)
    call(f"/runs/{long['id']}/resume", "POST")
    finished = settled(long["id"])
    assert (finished["status"], finished["output"]) == ("SUCCEEDED", {"answer": "ok"}), finished
    steps = call(f"/runs/{long['id']}/steps")
    assert [s["ordinal"] for s in steps] == list(range(1, 50)) and all(s["status"] == "completed" for s in steps)
    usage = call(f"/runs/{long['id']}/usage?limit=100")["items"]
    assert len(usage) == 25 and all(u["status"] == "reported" for u in usage), len(usage)
    assert [a["outcome"] for a in call(f"/runs/{long['id']}/attempts")] == ["PAUSED", "SUCCEEDED"]

    # With spending from the long run, a used-up stopping budget skips a real-model schedule's time.
    paid = schedule("Paid digest", reports, agent_version_id=long_run, input={"mode": "plain"})
    call("/budget", "PUT", {"monthly_limit_usd": "0.000001", "enforcement": "block"}, admin)
    due(paid)
    blocked = fired(paid, 1)
    assert (blocked["outcome"], blocked["reason"]) == ("skipped", "budget_exhausted"), blocked
    delete_budget(base, root, admin)

    # A paused run can be cancelled, and its deadline still applies.
    compose("stop", "worker")
    cancelled = call("/runs", "POST", {"agent_version_id": echo, "input": {"text": "drop"}}, expected=201)
    call(f"/runs/{cancelled['id']}/pause", "POST")
    assert call(f"/runs/{cancelled['id']}/cancel", "POST")["status"] == "CANCELLED"
    deadline = (datetime.now(UTC) + timedelta(seconds=4)).isoformat()
    expiring = call("/runs", "POST", {"agent_version_id": echo, "input": {"text": "expire"}, "deadline_at": deadline},
                    expected=201)
    call(f"/runs/{expiring['id']}/pause", "POST")
    compose("start", "worker")
    assert settled(expiring["id"])["status"] == "TIMED_OUT"

    if browser:
        subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser", "--",
                        "schedules.spec.ts"], cwd=Path(__file__).resolve().parents[1] / "dashboard", check=True,
                       env={**os.environ, "AGENTOS_TEST_URL": base, "AGENTOS_TEST_TENANT": tenant,
                            "AGENTOS_TEST_DEVELOPER": developer, "AGENTOS_TEST_VIEWER": viewer})

    # Deleting a schedule removes its history. Its runs remain, no longer linked to it.
    for gone_schedule in (hourly, review, paid):
        delete(f"/schedules/{gone_schedule['id']}")
    delete(f"/schedules/{hourly['id']}", 404)
    assert run(started["id"])["schedule_id"] is None
    assert sql(f"SELECT count(*) FROM schedule_fires WHERE schedule_id='{hourly['id']}'") == "0"
    actions = sql(f"""SELECT string_agg(DISTINCT action, ',' ORDER BY action) FROM audit_events
        WHERE tenant_id='{tenant}' AND action LIKE 'schedule.%'""")
    assert actions == "schedule.created,schedule.deleted,schedule.run_started,schedule.updated", actions
    compose("stop", "worker", "publisher")
    print("Schedule checks passed: previews, validation and roles, one run per due time, overlap, missed times, "
          "unpublished versions and budgets, pausing schedules, run now, pausing queued and running runs at a "
          "step boundary, resuming from the checkpoint, cancelling and timing out paused runs, and deletion.",
          flush=True)


def delete_budget(base, root, admin):
    with urlopen(Request(base + root + "/budget", method="DELETE", headers={"Authorization": "Bearer " + admin}),
                 timeout=15) as reply:
        assert reply.status == 204
