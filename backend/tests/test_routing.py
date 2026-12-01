"""Choosing an agent for a request in plain language: matching words, the model's choice, and the API's inputs."""
import asyncio
import json
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from agentos.contracts import AgentUpdate
from agentos.providers import Final, ModelFailure, Prices, Reply, ToolCall
from agentos.routing import NONE, TOOL, Candidate, Router, by_words, concepts, interpret, messages, shortlist, words
from agentos.routing_api import RouteInput, problem


def agent(name, description="", instructions="You are a helpful assistant.", tools=()):
    return Candidate(uuid4(), name, description, uuid4(), 1, "gpt-test", instructions, 300, tuple(tools))


WEATHER = agent("Weather desk", "Current conditions and forecasts for any city.",
                tools=[("weather_now", "Current temperature in Celsius and wind speed in km/h.")])
MATHS = agent("Number cruncher", "Arithmetic and unit conversions.",
              tools=[("calculator", "Evaluate an arithmetic expression.")])
REPOS = agent("Repository guide", "Answers questions about public GitHub repositories.",
              tools=[("deepwiki_ask_wiki_question", "Ask about a repository.")])
ALL = [WEATHER, MATHS, REPOS]


def test_words_ignore_filler_numbers_and_plural_endings():
    assert words("What's the weather in Tokyo right now?") == {"weather", "tokyo"}
    assert words("Forecasts, temperatures and 42 cities") == {"forecast", "temperature", "city"}
    assert words("weather_now") == {"weather"}


def test_everyday_words_reach_tools_named_otherwise():
    assert any("weather" in group for group in concepts("Is it raining in Paris?"))
    # An arithmetic expression asks for a calculator even without the word.
    assert any("calculator" in group for group in concepts("17 * 23"))


@pytest.mark.parametrize("prompt,expected", [
    ("What's the weather in Tokyo right now?", WEATHER),
    ("Will it be warmer in Delhi or London tomorrow?", WEATHER),
    ("What is 17 * 23?", MATHS),
    ("Please calculate a 15% tip on 80", MATHS),
    ("How is the fastapi/fastapi repo organized?", REPOS),
])
def test_matching_words_finds_the_agent_for_a_request(prompt, expected):
    decision = by_words(prompt, ALL)
    assert decision.candidate is expected and decision.method == "keywords", decision
    assert decision.scores[expected.agent_id] == max(decision.scores.values())


def test_no_agent_is_chosen_when_no_words_match():
    decision = by_words("Book me a flight to Lisbon", ALL)
    assert decision.candidate is None and "No agent" in decision.reason


def test_a_tie_goes_to_the_more_specialized_agent():
    general = agent("Helper", tools=[("weather_now", ""), ("calculator", ""), ("current_time", "")])
    special = agent("Forecaster", tools=[("weather_now", "")])
    assert by_words("weather in Oslo", [general, special]).candidate is special


def test_many_agents_are_shortlisted_by_their_words():
    crowd = [agent(f"Agent {i:02d}", "Does unrelated paperwork.") for i in range(30)]
    offered = shortlist("What's the weather in Rome?", crowd + [WEATHER])
    assert len(offered) == 20 and WEATHER in offered


def test_the_router_sees_each_agent_and_one_tool_to_choose_with():
    long = agent("Talker", "x" * 1000, "y" * 1000, [("tool_a", "z" * 500)])
    chat, tools = messages("Hello there", [WEATHER, long])
    assert [m["role"] for m in chat] == ["system", "user"] and chat[1]["content"] == "Hello there"
    system = chat[0]["content"]
    assert '"Weather desk"' in system and "weather_now: Current temperature" in system
    assert "x" * 400 not in system and "y" * 300 not in system and "z" * 120 not in system
    function = tools[0]["function"]
    assert function["name"] == TOOL and function["parameters"]["required"] == ["agent", "reason"]
    assert function["parameters"]["properties"]["agent"]["enum"] == ["Weather desk", "Talker", NONE]


def call(agent_name, reason="It fits."):
    return ToolCall(call_id="c1", name=TOOL, arguments={"agent": agent_name, "reason": reason})


def test_the_models_choice_is_read_from_its_tool_call():
    decision = interpret(call("Weather desk", "It has a weather tool."), ALL)
    assert (decision.candidate, decision.reason, decision.method) == (WEATHER, "It has a weather tool.", "model")
    assert interpret(call("weather DESK"), ALL).candidate is WEATHER
    nothing = interpret(call(NONE, "Nobody books flights."), ALL)
    assert nothing.candidate is None and nothing.reason == "Nobody books flights."
    assert interpret(call("Travel agent"), ALL) is None
    assert interpret(ToolCall(call_id="c1", name="weather_now", arguments={}), ALL) is None


def test_a_text_answer_is_accepted_when_it_is_unambiguous():
    assert interpret(Final(answer=json.dumps({"agent": "Number cruncher", "reason": "Maths."})), ALL).candidate is MATHS
    assert interpret(Final(answer="I would use Repository guide for this."), ALL).candidate is REPOS
    assert interpret(Final(answer="Either Weather desk or Number cruncher."), ALL) is None
    assert interpret(Final(answer="Sunny and 20 degrees."), ALL) is None


class Adapter:
    def __init__(self, reply=None, failure=None):
        self.reply, self.failure, self.calls = reply, failure, []

    async def complete(self, model, chat, tools, cap, parallel=False):
        self.calls.append((model, chat, tools, cap, parallel))
        if self.failure:
            raise self.failure
        return Reply(self.reply, "req-1")


def envelope(message, reason="tool_calls"):
    return {"choices": [{"message": message, "finish_reason": reason}],
            "usage": {"prompt_tokens": 300, "completion_tokens": 40}}


TOOL_REPLY = envelope({"tool_calls": [{"id": "c1", "type": "function", "function": {
    "name": TOOL, "arguments": json.dumps({"agent": "Weather desk", "reason": "It reads the weather."})}}]})


def ask(adapter, prices=Prices(Decimal("1"), Decimal("2"))):
    router = Router(adapter, "gpt-test", prices, 512, 5)
    return asyncio.run(router.ask("Weather in Rome?", ALL, messages("Weather in Rome?", ALL), 512))


def test_a_routing_call_records_its_choice_and_cost():
    adapter = Adapter(TOOL_REPLY)
    result = ask(adapter)
    assert result.decision.candidate is WEATHER and result.error is None
    assert (result.status, result.input_tokens, result.output_tokens) == ("reported", 300, 40)
    assert result.cost == Decimal("0.00038")
    model, chat, tools, cap, parallel = adapter.calls[0]
    assert (model, cap, parallel, tools[0]["function"]["name"]) == ("gpt-test", 512, False, TOOL)


def test_a_failed_routing_call_leaves_the_choice_to_words():
    refused = ask(Adapter(failure=ModelFailure("provider_rate_limited", retryable=True, rejected=True)))
    assert (refused.decision, refused.status, refused.error) == (None, "rejected", "provider_rate_limited")
    lost = ask(Adapter(failure=ModelFailure("provider_timeout", retryable=True)))
    assert (lost.status, lost.error) == ("unknown", "provider_timeout")
    truncated = ask(Adapter(envelope({"content": "Let me think"}, "length")))
    assert (truncated.decision, truncated.status, truncated.error) == (None, "reported", "output_limit_exceeded")
    unknown = ask(Adapter(envelope({"content": "Sunny."}, "stop")))
    assert (unknown.decision, unknown.error) == (None, "invalid_model_response")
    assert ask(Adapter(TOOL_REPLY), prices=None).cost is None


def test_route_requests_are_trimmed_and_bounded():
    assert RouteInput.model_validate({"prompt": "  Weather in Rome?  "}).prompt == "Weather in Rome?"
    for wrong in ({"prompt": "   "}, {"prompt": "x" * 8001}, {"prompt": "hi", "priority": 10}, {"prompt": "a\x00b"},
                  {"prompt": "hi", "agent": "Weather desk"}):
        with pytest.raises(ValidationError):
            RouteInput.model_validate(wrong)


def test_an_agent_update_changes_something():
    assert AgentUpdate.model_validate({"routable": False}).model_dump(exclude_none=True) == {"routable": False}
    with pytest.raises(ValidationError):
        AgentUpdate.model_validate({})
    with pytest.raises(ValidationError):
        AgentUpdate.model_validate({"name": "Renamed"})


def test_candidates_explain_why_the_router_skips_an_agent():
    ready = {"routable": True, "version_id": uuid4(), "provider": "openai-compatible", "served": True}
    assert problem(ready) is None
    assert problem({**ready, "routable": False}) == "routing_off"
    assert problem({**ready, "version_id": None, "provider": None}) == "no_published_version"
    assert problem({**ready, "provider": "mock"}) == "structured_input"
    assert problem({**ready, "served": False}) == "model_unserved"
