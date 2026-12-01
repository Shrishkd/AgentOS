"""Set up a ready-to-explore AgentOS workspace on the running local Compose stack.

    python scripts/demo.py           Tenant, admin token, tools, sample agents, runs, a schedule and a request
    python scripts/demo.py token     A fresh local token for the same tenant
    python scripts/demo.py --copy    Also copy the token to the clipboard

Run it from any directory after `docker compose up -d --build --wait`. It is safe to
repeat: the tenant, membership, tools, agents and schedule are reused, and each run adds new runs.
With a real model, it also asks the router a question in plain language.
Requires Python 3.12+ and Docker Compose. Uses only the standard library.
"""
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}
LIMITS = {"max_steps": 6, "max_tokens": 20000, "timeout_seconds": 600}
# The receipt agent costs nothing, so its schedule can stay active on any machine.
SCHEDULE = {"name": "Weekday receipt", "cron": "0 9 * * 1-5", "timezone": "UTC",
            "input": {"text": "Started by the demo's weekday schedule"}}

AGENTS = [
    {
        "name": "Demo tool runner",
        "description": "Mock model that calls the tool named in its input. Free and deterministic.",
        "version": {"instructions": "Call the requested tool, then report its result.",
                    "provider": "mock", "model": "deterministic",
                    "tools": ["text_length", "calculator", "inventory_lookup", "current_time"], "per_turn": 3},
        "runs": [
            {"count_text": "strawberry"},
            {"tool_call": {"name": "calculator", "arguments": {"expression": "17 * (3 + 4)"}}},
            {"tool_call": {"name": "inventory_lookup", "arguments": {"category": "hardware", "limit": 3}}},
            # One turn, three tools: each call runs as its own checkpointed step.
            {"tool_calls": [{"name": "calculator", "arguments": {"expression": "12 * 12"}},
                            {"name": "text_length", "arguments": {"text": "AgentOS"}},
                            {"name": "current_time", "arguments": {"timezone": "UTC"}}]},
        ],
    },
    {
        "name": "Demo report with approval",
        "description": "Saves a report only after a reviewer approves the exact document.",
        "version": {"instructions": "Create the requested report.", "provider": "mock", "model": "deterministic",
                    "tools": ["save_report"]},
        "runs": [{"tool_call": {"name": "save_report", "arguments": {
            "title": "Weekly update", "sections": ["All scheduled jobs completed.", "No incidents were opened."]}}}],
    },
    {
        "name": "Demo receipt",
        "description": "No model. Returns a SHA-256 receipt of the input to exercise queues and workers.",
        "version": {"instructions": "Return a receipt for the submitted input.", "provider": "builtin",
                    "model": "receipt", "tools": []},
        "runs": [{"order": 1042, "items": ["keyboard", "monitor"]}],
    },
]


# A workspace HTTP tool. Open-Meteo is free, needs no key and is on the local stack's allow-list.
WEATHER = {
    "name": "weather_now",
    "description": "Current temperature in Celsius and wind speed in km/h at a latitude and longitude.",
    "method": "GET",
    "url": "https://api.open-meteo.com/v1/forecast?current=temperature_2m,wind_speed_10m",
    "parameters": [
        {"name": "latitude", "type": "number", "minimum": -90, "maximum": 90, "description": "Decimal degrees"},
        {"name": "longitude", "type": "number", "minimum": -180, "maximum": 180, "description": "Decimal degrees"},
    ],
}
WEATHER_HOST = "api.open-meteo.com"

WEATHER_AGENT = {
    "name": "Demo web service",
    "description": "Mock model that calls weather_now, a workspace HTTP tool backed by Open-Meteo.",
    "version": {"instructions": "Call the requested tool, then report its result.",
                "provider": "mock", "model": "deterministic", "tools": ["weather_now"]},
    "runs": [{"tool_call": {"name": "weather_now", "arguments": {"latitude": 35.68, "longitude": 139.69}}}],
}


# Descriptions earlier demos gave. The router reads descriptions, so these are replaced with clearer ones,
# but a description someone wrote themselves is kept.
EARLIER_DESCRIPTIONS = {"A real model that decides which granted tool each step needs."}


def ask_prompt(weather: bool) -> str:
    return "What's the weather in Tokyo right now?" if weather else "What is 17 * 23, and what time is it in Tokyo?"


def real_model_agent(model: str, weather: bool = False) -> dict:
    tools = ["calculator", "text_length", "current_time"] + (["weather_now"] if weather else [])
    runs = [{"request": "Use the calculator tool to compute 17 * 23."},
            {"request": "Use the text_length tool to count the characters in strawberry."},
            {"request": "Using the tools, what is the time in Tokyo right now, and what is 12 * 12?"}]
    if weather:
        runs.append({"request": "Use the weather_now tool: what is the weather in Tokyo right now?"})
    return {
        "name": f"Demo assistant ({model})"[:128],
        "description": ("Answers everyday questions with a calculator, a character counter and world clocks"
                        + (", and reports the current weather anywhere." if weather else ".")),
        "version": {"instructions": ("You are a helpful assistant. Use the granted tools when they help. "
                                     "After a tool responds, answer with the result in one short sentence."),
                    "provider": "openai-compatible", "model": model, "tools": tools, "per_turn": 3},
        "runs": runs,
    }


# A public MCP server that answers questions about GitHub repositories. It needs no key.
DEEPWIKI = {"name": "deepwiki", "url": "https://mcp.deepwiki.com/mcp"}
DEEPWIKI_HOST = "mcp.deepwiki.com"
DEEPWIKI_TOOLS = ("read_wiki_structure", "ask_wiki_question")


def repository_agent(model: str, wiki: list[str]) -> dict:
    return {
        "name": f"Demo repository guide ({model})"[:128],
        "description": "A real model that answers questions about GitHub repositories with DeepWiki's MCP tools.",
        "version": {"instructions": ("Answer questions about public GitHub repositories. Use the DeepWiki tools to "
                                     "look things up, then answer in at most three sentences."),
                    "provider": "openai-compatible", "model": model, "tools": wiki, "per_turn": 2},
        "runs": [{"request": "What is the fastapi/fastapi repository, and what are its main parts?"}],
    }


def plan(models: list[dict], weather: bool = False, wiki: list[str] | tuple = ()) -> list[dict]:
    """The fixed agents, the HTTP tool agent, and agents per served remote model, including one for DeepWiki.

    MCP tools get no mock agent: the mock answers with the whole tool result, and a wiki page is longer
    than a typical output cap.
    """
    remote = [m["model"] for m in models if m["provider"] == "openai-compatible" and m["workers"] > 0]
    agents = AGENTS + ([WEATHER_AGENT] if weather else []) + [real_model_agent(model, weather) for model in remote]
    return agents + ([repository_agent(model, sorted(wiki)) for model in remote] if wiki else [])


def token_expiry(token: str) -> datetime | None:
    try:
        part = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return datetime.fromtimestamp(claims["exp"]).astimezone()
    except (IndexError, KeyError, ValueError, TypeError):
        return None


class Compose:
    def __init__(self, project: str | None, files: list[str]):
        self.prefix = ["docker", "compose"] + (["-p", project] if project else [])
        # Any -f replaces Compose's default file, so keep the base file first.
        for name in ["compose.yaml", *files] if files else []:
            self.prefix += ["-f", name]

    def operator(self, *args: str) -> str:
        result = subprocess.run([*self.prefix, "run", "--rm", "--no-deps", "-T", "operator", *args],
                                cwd=ROOT, capture_output=True, text=True)
        if result.returncode:
            raise SystemExit(f"operator {args[0]} failed:\n{result.stderr.strip()[-2000:]}")
        return result.stdout.strip().splitlines()[-1].strip()

    def build_operator(self) -> None:
        result = subprocess.run([*self.prefix, "build", "operator"], cwd=ROOT, capture_output=True, text=True)
        if result.returncode:
            raise SystemExit("Could not build the operator image:\n" + result.stderr.strip()[-2000:])


class Api:
    def __init__(self, base: str, tenant: str = "", token: str = ""):
        self.base, self.tenant, self.token = base.rstrip("/"), tenant, token

    def call(self, method: str, path: str, body=None, key: str | None = None, scoped: bool = True):
        url = self.base + (f"/v1/tenants/{self.tenant}" if scoped else "") + path
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if key:
            headers["Idempotency-Key"] = key
        request = Request(url, data=json.dumps(body).encode() if body is not None else None,
                          headers=headers, method=method)
        try:
            response = urlopen(request, timeout=20)
        except HTTPError as error:
            response = error
        with response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None

    def ok(self, method: str, path: str, body=None, key: str | None = None):
        status, data = self.call(method, path, body, key)
        if status >= 300:
            message = (data or {}).get("error", {}).get("message", "")
            raise SystemExit(f"{method} {path} returned HTTP {status}. {message}")
        return data

    def pages(self, path: str):
        cursor = None
        while True:
            page = self.ok("GET", path + "?limit=100" + (f"&cursor={cursor}" if cursor else ""))
            yield from page["items"]
            cursor = page["next_cursor"]
            if not cursor:
                return


def wait_until_ready(api: Api, seconds: float = 90) -> None:
    deadline = monotonic() + seconds
    while True:
        try:
            if api.call("GET", "/health/ready", scoped=False)[0] == 200:
                return
        except (URLError, ConnectionError, TimeoutError):
            pass
        if monotonic() > deadline:
            raise SystemExit(f"AgentOS is not ready at {api.base}. Start it with: docker compose up -d --build --wait")
        sleep(2)


def install_tools(api: Api) -> dict[str, str]:
    installed = {}
    for tool in api.ok("GET", "/tools/catalog"):
        row = api.ok("POST", "/tools", {"name": tool["name"]})
        if not row["enabled"]:
            row = api.ok("PATCH", f"/tools/{row['id']}", {"enabled": True})
        installed[tool["name"]] = row["id"]
    return installed


def define_http_tools(api: Api) -> dict[str, str]:
    """Define weather_now when the deployment allows its host. Saving it again reuses the same version."""
    if WEATHER_HOST not in api.ok("GET", "/tools/http-hosts")["hosts"]:
        return {}
    row = api.ok("POST", "/tools/http", WEATHER)
    if not row["enabled"]:
        row = api.ok("PATCH", f"/tools/{row['id']}", {"enabled": True})
    return {WEATHER["name"]: row["id"]}


def connect_deepwiki(api: Api, seconds: float = 45) -> dict[str, str]:
    """Connect DeepWiki when its host is allowed, wait for a worker to discover it, and add two read-only tools."""
    if DEEPWIKI_HOST not in api.ok("GET", "/tools/http-hosts")["hosts"]:
        return {}
    server = next((s for s in api.pages("/mcp-servers") if s["name"] == DEEPWIKI["name"]), None)
    if server is None:
        server = api.ok("POST", "/mcp-servers", DEEPWIKI)
    elif server["status"] == "failed":
        server = api.ok("POST", f"/mcp-servers/{server['id']}/discover")
    deadline = monotonic() + seconds
    while server["status"] in ("requested", "syncing") and monotonic() < deadline:
        sleep(1.5)
        server = api.ok("GET", f"/mcp-servers/{server['id']}")
    listed = {t["name"] for t in server["tools"] if not t.get("problem")}
    wanted = [name for name in DEEPWIKI_TOOLS if name in listed]
    if server["status"] != "ready" or not wanted:
        return {}
    # DeepWiki only reads public documentation, so its tools may run without approval.
    rows = api.ok("POST", f"/mcp-servers/{server['id']}/tools",
                  {"tools": [{"name": name, "read_only": True, "timeout_seconds": 60} for name in wanted]})["items"]
    for row in rows:
        if not row["enabled"]:
            api.ok("PATCH", f"/tools/{row['id']}", {"enabled": True})
    return {row["name"]: row["id"] for row in rows}


def ensure_agent(api: Api, spec: dict, tools: dict[str, str], agents: dict[str, dict]) -> tuple[str, str]:
    """Reuse the named agent and a matching published version, or create them."""
    agent = agents.get(spec["name"]) or api.ok("POST", "/agents", {"name": spec["name"],
                                                                   "description": spec["description"]})
    if agent["description"] in EARLIER_DESCRIPTIONS and agent["description"] != spec["description"]:
        agent = api.ok("PATCH", f"/agents/{agent['id']}", {"description": spec["description"]})
    wanted = spec["version"]
    grants = sorted(tools[name] for name in wanted["tools"])
    versions = f"/agents/{agent['id']}/versions"
    for version in api.pages(versions):
        if (version["state"] == "PUBLISHED" and version["provider"] == wanted["provider"]
                and version["model"] == wanted["model"] and sorted(version["tool_version_ids"]) == grants
                and version["limits"].get("max_tool_calls_per_turn", 1) == wanted.get("per_turn", 1)):
            return agent["id"], version["id"]
    version = api.ok("POST", versions, {"instructions": wanted["instructions"], "provider": wanted["provider"],
                                        "model": wanted["model"], "tool_version_ids": grants,
                                        "limits": {**LIMITS, "max_tool_calls_per_turn": wanted.get("per_turn", 1)}})
    api.ok("POST", f"{versions}/{version['id']}/publish")
    return agent["id"], version["id"]


def settle(api: Api, runs: list[dict], seconds: float) -> None:
    deadline = monotonic() + seconds
    while monotonic() < deadline and any(r["status"] not in TERMINAL | {"WAITING_FOR_APPROVAL"} for r in runs):
        sleep(1.5)
        for run in runs:
            if run["status"] not in TERMINAL:
                run["status"] = api.ok("GET", f"/runs/{run['id']}")["status"]


def ask(api: Api, prompt: str, seconds: float = 45) -> dict | None:
    """Ask in plain language and wait until a worker routes the request to an agent."""
    status, route = api.call("POST", "/routes", {"prompt": prompt}, key=str(uuid4()))
    if status not in (200, 202):
        return None
    deadline = monotonic() + seconds
    while route["status"] == "pending" and monotonic() < deadline:
        sleep(1)
        route = api.ok("GET", f"/routes/{route['id']}")
    return route


def copy_to_clipboard(text: str) -> bool:
    for command in (["clip"], ["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(command[0]):
            subprocess.run(command, input=text, text=True, check=False)
            return True
    return False


def ensure_schedule(api: Api, agent_id: str) -> dict:
    """A schedule for the free receipt agent, so the Schedules page shows one at work."""
    for schedule in api.pages("/schedules"):
        if schedule["name"] == SCHEDULE["name"]:
            return schedule
    return api.ok("POST", "/schedules", {**SCHEDULE, "agent_id": agent_id})


def cli_example(agents: list[str]) -> str:
    """A first CLI command for the demo's agents: a real model if one is served, else the receipt."""
    assistant = next((name for name in agents if name.startswith("Demo assistant")), None)
    if assistant:
        return f'agentos run "{assistant}" --text "What can you help me with?"'
    return 'agentos run "Demo receipt" --text "Hello"' if "Demo receipt" in agents else "agentos agents"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", choices=["setup", "token"], default="setup")
    parser.add_argument("--url", default=f"http://127.0.0.1:{os.environ.get('AGENTOS_PORT', '8080')}",
                        help="dashboard gateway URL (default %(default)s)")
    parser.add_argument("--tenant", default="demo", help="tenant slug (default %(default)s)")
    parser.add_argument("--subject", default="demo-admin", help="local identity subject (default %(default)s)")
    parser.add_argument("--project", help="Compose project name, if not the default")
    parser.add_argument("-f", "--file", action="append", default=[], help="extra Compose file, repeatable")
    parser.add_argument("--no-runs", action="store_true", help="create agents without submitting runs")
    parser.add_argument("--copy", action="store_true", help="copy the token to the clipboard")
    args = parser.parse_args()

    compose = Compose(args.project, args.file)
    api = Api(args.url)
    wait_until_ready(api)
    compose.build_operator()
    api.tenant = compose.operator("grant", "--tenant", args.tenant, "--subject", args.subject, "--role", "admin")
    api.token = compose.operator("token", "--subject", args.subject)

    runs = []
    agents_made = []
    real_model = False
    tools = {}
    schedule = None
    route = None
    if args.command == "setup":
        tools = install_tools(api)
        tools.update(define_http_tools(api))
        weather = "weather_now" in tools
        wiki = connect_deepwiki(api)
        tools.update(wiki)
        models = api.ok("GET", "/models")["items"]
        real_model = any(s["version"]["provider"] == "openai-compatible" for s in plan(models, weather, list(wiki)))
        existing = {a["name"]: a for a in api.pages("/agents")}
        for spec in plan(models, weather, list(wiki)):
            agent_id, version_id = ensure_agent(api, spec, tools, existing)
            agents_made.append(spec["name"])
            if spec["name"] == "Demo receipt":
                schedule = ensure_schedule(api, agent_id)
            for body in [] if args.no_runs else spec["runs"]:
                run = api.ok("POST", "/runs", {"agent_version_id": version_id, "input": body}, key=str(uuid4()))
                runs.append({"agent": spec["name"], "id": run["id"], "status": run["status"]})
        if real_model and not args.no_runs:
            route = ask(api, ask_prompt("weather_now" in tools))
            if route and route["run_id"]:
                runs.append({"agent": route["agent_name"], "id": route["run_id"], "status": "QUEUED"})
        settle(api, runs, 25)

    expiry = token_expiry(api.token)
    copied = args.copy and copy_to_clipboard(api.token)
    print()
    print("AgentOS demo workspace is ready." if args.command == "setup" else "New access token issued.")
    print()
    print(f"  Dashboard  {args.url}")
    print(f"  Tenant ID  {api.tenant}")
    print(f"  Token      {api.token}")
    if expiry:
        print(f"             valid until {expiry:%Y-%m-%d %H:%M %Z}{', copied to the clipboard' if copied else ''}")
    if agents_made:
        print()
        print("  Agents     " + "\n             ".join(agents_made))
    if schedule:
        print()
        print(f"  Schedule   {schedule['name']}: {schedule['description'].lower()} {schedule['timezone']}, "
              "running Demo receipt")
    if runs:
        print()
        width = max(len(r["agent"]) for r in runs)
        for run in runs:
            note = "  <- approve it in the Approvals inbox" if run["status"] == "WAITING_FOR_APPROVAL" else ""
            print(f"  {run['agent']:<{width}}  {run['status'].lower():<21} {args.url}/runs/{run['id']}{note}")
    if route:
        print()
        print(f"  Asked      {route['prompt']}")
        if route["agent_name"]:
            print(f"             The router chose {route['agent_name']}: {route['reason']}")
        else:
            print(f"             {route['reason'] or 'The router is still choosing an agent.'}")
        print(f"             {args.url}/ask?route={route['id']}")
    if args.command == "setup" and not any(name.startswith("deepwiki_") for name in tools):
        print()
        print(f"  The DeepWiki MCP server was not connected. Allow {DEEPWIKI_HOST} in AGENTOS_TOOL_HOSTS to add it.")
    if args.command == "setup" and "weather_now" not in tools:
        print()
        print(f"  {WEATHER_HOST} is not in AGENTOS_TOOL_HOSTS, so the demo skipped the HTTP tool agent.")
    if args.command == "setup" and not real_model:
        print()
        print("  No worker serves a real model, so the demo skipped the LLM agent.")
        print("  See docs/operations/model-runtime.md to connect Ollama or another server.")
    print()
    print("  Paste the tenant ID and token into the dashboard. For a new token later:")
    print("    python scripts/demo.py token")
    print()
    print("  Or use the command line (pip install ./cli once):")
    print(f"    agentos login --url {args.url} --tenant {api.tenant}")
    print("    " + cli_example(agents_made))
    if real_model:
        print(f'    agentos ask "{ask_prompt("weather_now" in tools)}"   let the router choose the agent')
    print("    agentos listen      receive signed webhooks here as runs finish")
    print()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
