"""Several tool calls in one model turn: parsing, the parallel request flag and the mock model."""
import asyncio
import json

import httpx
import pytest

from agentos.providers import ChatAdapter, MockAdapter, ModelFailure, Reply, ToolBatch, ToolCall


def calls(*names, ids=None):
    ids = ids or [f"c{i}" for i in range(1, len(names) + 1)]
    return [{"id": i, "type": "function", "function": {"name": n, "arguments": json.dumps({"text": n})}}
            for i, n in zip(ids, names)]


def reply(tool_calls):
    return Reply({"choices": [{"message": {"tool_calls": tool_calls}, "finish_reason": "tool_calls"}]}, None)


def test_one_call_keeps_the_single_call_shape_and_several_become_a_batch():
    single = reply(calls("text_length")).action(4)
    assert isinstance(single, ToolCall) and single.model_dump()["kind"] == "tool"
    batch = reply(calls("text_length", "calculator")).action(2)
    assert isinstance(batch, ToolBatch) and [c.name for c in batch.calls] == ["text_length", "calculator"]


@pytest.mark.parametrize("count,cap", [(2, 1), (3, 2), (9, 8)])
def test_more_calls_than_the_version_allows_fail_clearly(count, cap):
    with pytest.raises(ModelFailure, match="too_many_tool_calls"):
        reply(calls(*["text_length"] * count)).action(cap)


def test_duplicate_call_ids_are_an_invalid_response():
    with pytest.raises(ModelFailure, match="invalid_model_response"):
        reply(calls("text_length", "calculator", ids=["same", "same"])).action(2)


@pytest.mark.parametrize("parallel", [True, False])
def test_adapter_requests_parallel_calls_only_when_allowed(parallel):
    sent = []

    async def run():
        def handle(request):
            sent.append(json.loads(request.content))
            body = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(body).encode()))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            adapter = ChatAdapter(client, "https://fixture.invalid/v1/chat/completions", 1)
            await adapter.complete("m", [{"role": "user", "content": "hi"}], [{"type": "function"}], 5, parallel)
    asyncio.run(run())
    assert sent[0]["parallel_tool_calls"] is parallel


def test_mock_proposes_every_listed_call_and_answers_with_all_results():
    async def run():
        mock = MockAdapter()
        user = {"role": "user", "content": json.dumps({"tool_calls": [
            {"name": "text_length", "arguments": {"text": "ab"}}, {"name": "calculator", "arguments": {"expression": "1+1"}}]})}
        proposal = (await mock.complete("deterministic", [user], [], 4096)).action(2)
        assert [c.call_id for c in proposal.calls] == ["mock_1", "mock_2"]
        tools = [{"role": "tool", "tool_call_id": "mock_1", "content": '{"length":2}'},
                 {"role": "tool", "tool_call_id": "mock_2", "content": '{"value":2}'}]
        answer = (await mock.complete("deterministic", [user, {"role": "assistant"}, *tools], [], 4096)).action(2)
        assert json.loads(answer.answer) == [{"length": 2}, {"value": 2}]
    asyncio.run(run())
