"""Exercise a disposable Compose project. Run from any directory with Python 3.12+."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import uuid4

from check_registry import check_registry, request_json
from check_workers import check_workers
from check_models import check_models
from check_observability import check_observability
from check_recovery import check_recovery
from check_approvals import check_approvals
from check_http_tools import check_http_tools
from check_secrets import check_secrets
from check_mcp import check_mcp
from check_webhooks import check_webhooks
from check_cli import check_cli
from check_budgets import check_budgets
from check_schedules import check_schedules
from check_routing import check_routing

ROOT = Path(__file__).resolve().parents[1]


def await_json(base: str, path: str, status: int, expected: dict) -> None:
    deadline = monotonic() + 90
    last = None
    while monotonic() < deadline:
        try:
            try:
                response = urlopen(base + path, timeout=5)
            except HTTPError as error:
                response = error
            with response:
                last = (response.status, json.load(response))
            if last[0] == status and all(last[1].get(k) == v for k, v in expected.items()):
                return
        except (URLError, TimeoutError, ValueError, ConnectionError) as error:
            last = str(error)
        sleep(1)
    raise AssertionError(f"{path} expected {status} {expected}, last response {last}")


def main(browser: bool, observability: bool, benchmark_report: Path | None = None, benchmark_only: bool = False) -> None:
    project = f"agentos-test-{uuid4().hex}"
    env = {**os.environ, "AGENTOS_PORT": "0", "AGENTOS_GRAFANA_PORT": "0", "AGENTOS_JAEGER_PORT": "0"}
    monitoring = ["-f", str(ROOT / "compose.observability.yaml")] if observability else []

    if benchmark_report:
        monitoring.extend(["-f", str(ROOT / "scripts/fixtures/benchmark-compose.yaml")])

    def compose(*args: str, capture: bool = False, stdin: str | None = None) -> str:
        result = subprocess.run(
            ["docker", "compose", "-p", project, "--env-file", str(ROOT / "scripts/fixtures/isolated-env.txt"),
             "-f", str(ROOT / "compose.yaml"),
             "-f", str(ROOT / "scripts/fixtures/model-compose.yaml"), *monitoring, *args],
            cwd=ROOT, env=env, check=True, input=stdin.encode("utf-8") if stdin is not None else None,
            stdout=subprocess.PIPE if capture else None,
        )
        return (result.stdout or b"").decode("utf-8").strip()

    def start(*options: str) -> str:
        compose("up", "-d", *options)
        base = "http://" + compose("port", "dashboard", "8080", capture=True)
        await_json(base, "/health/ready", 200, {"status": "ready"})
        await_json(base, "/health/jetstream", 200, {"status": "ok"})
        return base

    def sql(query: str) -> str:
        return compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "agentos",
                       "-v", "ON_ERROR_STOP=1", "-Atc", query, capture=True)

    try:
        if benchmark_only:
            from benchmark import run_benchmark
            base = start("--build", "--scale", "worker=2")
            compose("build", "operator")
            run_benchmark(base, compose, sql, None, benchmark_report, observability)
            return
        # Exercise admission and destructive migration fixtures before enabling dispatch.
        base = start("--build", "--scale", "worker=0", "--scale", "publisher=0")
        await_json(base, "/health/live", 200, {"status": "alive"})
        with urlopen(base + "/", timeout=5) as response:
            assert "AgentOS" in response.read().decode()
        if browser:
            subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser",
                            "--", "system-health.spec.ts"],
                           cwd=ROOT / "dashboard", env={**env, "AGENTOS_TEST_URL": base}, check=True)
        # Compare with the code's own head so a new migration does not need a test edit.
        head = compose("run", "--rm", "--no-deps", "-T", "migrate", "alembic", "heads", capture=True).split()[0]
        assert sql("SELECT version_num FROM alembic_version") == head, head
        sql("CREATE TABLE persistence_probe AS SELECT 42 AS value")
        compose("run", "--rm", "--no-deps", "migrate")
        compose("run", "--rm", "--no-deps", "migrate", "alembic", "downgrade", "base")
        await_json(base, "/health/ready", 503, {"checks": {"postgresql": "down", "redis": "up"}})
        compose("run", "--rm", "--no-deps", "migrate")
        await_json(base, "/health/ready", 200, {"status": "ready"})
        compose("build", "operator")
        run_path, token, run_id = check_registry(base, compose, sql)
        # Previous phases left two model runs queued. Exercise that backlog before lease-order fixtures.
        remote = check_models(base, run_path, token, compose, sql)
        if observability:
            check_observability(base, run_path, token, remote, compose, sql)
        if browser:
            dashboard_tenant = compose("run", "--rm", "--no-deps", "-T", "operator", "grant", "--tenant",
                                       "dashboard-test", "--subject", "dashboard-tester", "--role", "developer", capture=True)
            dashboard_token = compose("run", "--rm", "--no-deps", "-T", "operator", "token",
                                      "--subject", "dashboard-tester", capture=True)
            compose("start", "publisher", "worker")
            subprocess.run([shutil.which("npm.cmd" if os.name == "nt" else "npm"), "run", "test:browser",
                            "--", "workspace.spec.ts"], cwd=ROOT / "dashboard",
                           env={**env, "AGENTOS_TEST_URL": base, "AGENTOS_TEST_TENANT": dashboard_tenant,
                                "AGENTOS_DASHBOARD_TOKEN": dashboard_token}, check=True)
            compose("stop", "publisher", "worker")
        check_approvals(base, run_path, token, compose, sql, browser)
        check_http_tools(base, run_path, token, compose, sql, browser)
        check_secrets(base, run_path, token, compose, sql, browser)
        check_mcp(base, run_path, token, compose, sql, browser)
        check_webhooks(base, run_path, token, compose, sql, browser)
        check_cli(base, run_path, token, compose, sql)
        check_budgets(base, run_path, token, compose, sql, browser)
        check_schedules(base, run_path, token, compose, sql, browser)
        check_routing(base, run_path, token, compose, sql, browser)
        check_workers(base, run_path, token, compose, sql)
        recovery = check_recovery(base, run_path, token, remote, compose, sql)
        if benchmark_report:
            from benchmark import run_benchmark
            run_benchmark(base, compose, sql, recovery, benchmark_report, observability)
        for service in ("redis", "postgres"):
            compose("stop", service)
            await_json(base, "/health/live", 200, {"status": "alive"})
            await_json(base, "/health/ready", 503, {
                "checks": {"postgresql": "down" if service == "postgres" else "up",
                           "redis": "down" if service == "redis" else "up"},
            })
            compose("start", service)
            await_json(base, "/health/ready", 200, {"status": "ready"})
        compose("stop", "nats")
        await_json(base, "/health/ready", 200, {"status": "ready"})
        try:
            with urlopen(base + "/health/jetstream", timeout=10) as response:
                raise AssertionError(f"Stopped broker returned {response.status}")
        except HTTPError as error:
            assert error.code in {502, 503, 504}
        compose("down")
        base = start()
        assert sql("SELECT value FROM persistence_probe") == "42"
        assert request_json(base + run_path, token=token)[1]["id"] == run_id
        print("Foundation checks passed, including migration replay, dependency outages and volume reuse.")
    except Exception:
        compose("ps", "-a")
        compose("logs", "--tail", "30", "api", "migrate", "dashboard", "worker", "publisher", "nats")
        raise
    finally:
        # The random project owns these volumes. Never use the developer's project name.
        compose("--profile", "tools", "down", "--volumes", "--remove-orphans", "--rmi", "local")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true", help="also run the installed Playwright suite")
    parser.add_argument("--observability", action="store_true", help="also exercise Grafana, Prometheus, Jaeger and SSE")
    parser.add_argument("--benchmark-report", type=Path, metavar="JSON", help="run the bounded k6 workloads and write raw measurements")
    parser.add_argument("--benchmark-only", action="store_true", help="run load and fault benchmarks on a fresh stack")
    args = parser.parse_args()
    if args.benchmark_only and (not args.benchmark_report or args.browser):
        parser.error("--benchmark-only requires --benchmark-report and runs independently of --browser")
    main(args.browser, args.observability, args.benchmark_report, args.benchmark_only)
