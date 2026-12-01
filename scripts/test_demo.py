import base64
import json
import sys
from pathlib import Path

from demo import AGENTS, SCHEDULE, WEATHER, WEATHER_AGENT, cli_example, ensure_schedule, plan, token_expiry

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def test_real_model_agent_only_for_models_a_healthy_worker_serves():
    models = [{"provider": "mock", "model": "deterministic", "workers": 2, "slots": 4},
              {"provider": "openai-compatible", "model": "llama3.2:3b", "workers": 1, "slots": 2},
              {"provider": "openai-compatible", "model": "gone", "workers": 0, "slots": 0}]
    names = [agent["name"] for agent in plan(models)]
    assert names == [a["name"] for a in AGENTS] + ["Demo assistant (llama3.2:3b)"]
    assert plan(models[:1]) == AGENTS
    assert plan(models[:1], weather=True) == AGENTS + [WEATHER_AGENT]
    assistant = plan(models, weather=True)[-1]
    assert "weather_now" in assistant["version"]["tools"] and len(assistant["runs"]) == 4
    wiki = ["deepwiki_read_wiki_structure", "deepwiki_ask_wiki_question"]
    names = [agent["name"] for agent in plan(models, wiki=wiki)]
    assert names[-2:] == ["Demo assistant (llama3.2:3b)", "Demo repository guide (llama3.2:3b)"]
    assert plan(models, wiki=wiki)[-1]["version"]["tools"] == sorted(wiki)
    assert plan(models[:1], wiki=wiki) == AGENTS


def test_demo_agents_only_use_deployed_tools_and_valid_limits():
    deployed = {"text_length", "calculator", "inventory_lookup", "web_search", "http_get", "save_report",
                "current_time", "wikipedia_summary", WEATHER["name"], "deepwiki_read_wiki_structure",
                "deepwiki_ask_wiki_question"}
    for agent in plan([{"provider": "openai-compatible", "model": "m", "workers": 1, "slots": 1}], weather=True,
                      wiki=["deepwiki_read_wiki_structure", "deepwiki_ask_wiki_question"]):
        assert set(agent["version"]["tools"]) <= deployed
        assert agent["runs"] and len(agent["name"]) <= 128
        assert agent["version"]["provider"] != "builtin" or not agent["version"]["tools"]
        assert 1 <= agent["version"].get("per_turn", 1) <= 8
        for run in agent["runs"]:
            assert len(run.get("tool_calls", [])) <= agent["version"].get("per_turn", 1)


def test_the_weather_tool_is_a_valid_definition():
    from agentos.http_tools import HttpToolInput
    spec = HttpToolInput.model_validate(WEATHER)
    url, body = spec.request({"latitude": 35.68, "longitude": 139.69})
    assert url == ("https://api.open-meteo.com/v1/forecast?current=temperature_2m%2Cwind_speed_10m"
                   "&latitude=35.68&longitude=139.69") and body is None
    for run in WEATHER_AGENT["runs"]:
        spec.arguments().model_validate(run["tool_call"]["arguments"])


def test_token_expiry_reads_the_exp_claim():
    claims = base64.urlsafe_b64encode(json.dumps({"exp": 2_000_000_000}).encode()).decode().rstrip("=")
    assert token_expiry(f"header.{claims}.signature").timestamp() == 2_000_000_000
    assert token_expiry("not-a-token") is None


def test_the_cli_example_prefers_a_real_model():
    assert cli_example(["Demo receipt", "Demo assistant (openai/gpt-oss-120b)"]) == (
        'agentos run "Demo assistant (openai/gpt-oss-120b)" --text "What can you help me with?"')
    assert cli_example(["Demo tool runner", "Demo receipt"]) == 'agentos run "Demo receipt" --text "Hello"'
    assert cli_example([]) == "agentos agents"


class FakeApi:
    def __init__(self, existing):
        self.existing, self.posted = existing, []

    def pages(self, path):
        assert path == "/schedules"
        return iter(self.existing)

    def ok(self, method, path, body=None, key=None):
        self.posted.append((method, path, body))
        return {**body, "id": "new", "description": "Weekdays at 09:00"}


def test_the_demo_schedule_is_reused_or_added_for_the_receipt_agent():
    from agentos.cron import next_after, parse, zone
    from datetime import UTC, datetime
    next_after(parse(SCHEDULE["cron"]), datetime.now(UTC), zone(SCHEDULE["timezone"]))
    added = FakeApi([{"name": "Other", "id": "x"}])
    assert ensure_schedule(added, "agent-1")["id"] == "new"
    assert added.posted == [("POST", "/schedules", {**SCHEDULE, "agent_id": "agent-1"})]
    kept = FakeApi([{"name": "Weekday receipt", "id": "old"}])
    assert ensure_schedule(kept, "agent-1")["id"] == "old" and kept.posted == []


def test_demo_agents_tell_the_router_what_they_do():
    from demo import EARLIER_DESCRIPTIONS, ask_prompt, real_model_agent
    with_weather, without = real_model_agent("m", weather=True), real_model_agent("m")
    assert "weather" in with_weather["description"] and "weather" not in without["description"]
    # A description an earlier demo wrote is replaced. One somebody wrote is not in this set, so it is kept.
    assert with_weather["description"] not in EARLIER_DESCRIPTIONS
    assert ask_prompt(True) == "What's the weather in Tokyo right now?"
    assert "17 * 23" in ask_prompt(False)
