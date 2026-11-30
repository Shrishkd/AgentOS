import base64
import json

from demo import AGENTS, plan, token_expiry


def test_real_model_agent_only_for_models_a_healthy_worker_serves():
    models = [{"provider": "mock", "model": "deterministic", "workers": 2, "slots": 4},
              {"provider": "openai-compatible", "model": "llama3.2:3b", "workers": 1, "slots": 2},
              {"provider": "openai-compatible", "model": "gone", "workers": 0, "slots": 0}]
    names = [agent["name"] for agent in plan(models)]
    assert names == [a["name"] for a in AGENTS] + ["Demo assistant (llama3.2:3b)"]
    assert plan(models[:1]) == AGENTS


def test_demo_agents_only_use_deployed_tools_and_valid_limits():
    deployed = {"text_length", "calculator", "inventory_lookup", "web_search", "http_get", "save_report",
                "current_time", "wikipedia_summary"}
    for agent in plan([{"provider": "openai-compatible", "model": "m", "workers": 1, "slots": 1}]):
        assert set(agent["version"]["tools"]) <= deployed
        assert agent["runs"] and len(agent["name"]) <= 128
        assert agent["version"]["provider"] != "builtin" or not agent["version"]["tools"]
        assert 1 <= agent["version"].get("per_turn", 1) <= 8
        for run in agent["runs"]:
            assert len(run.get("tool_calls", [])) <= agent["version"].get("per_turn", 1)


def test_token_expiry_reads_the_exp_claim():
    claims = base64.urlsafe_b64encode(json.dumps({"exp": 2_000_000_000}).encode()).decode().rstrip("=")
    assert token_expiry(f"header.{claims}.signature").timestamp() == 2_000_000_000
    assert token_expiry("not-a-token") is None
