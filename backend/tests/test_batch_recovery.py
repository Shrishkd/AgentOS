"""A turn with several tool calls: result order, mid-turn recovery and the version limit."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from agentos.checkpoints import Continuation, initial, restore
from agentos.contracts import VersionInput
from agentos.providers import ModelFailure

from test_tool_batches import calls, reply


def test_batch_results_reach_the_model_together_in_proposal_order():
    batch = reply(calls("text_length", "calculator")).action(2)
    cursor = Continuation([{"role": "system", "content": "s"}, {"role": "user", "content": "{}"}], 2, batch)
    assert (cursor.next_action, cursor.pending_call.name, cursor.after_pending) == ("tool", "text_length", "tool")
    cursor.applied_tool({"length": 11})
    assert len(cursor.messages) == 2 and cursor.pending_call.name == "calculator"
    assert cursor.after_pending == "model"
    cursor.applied_tool({"value": 4})
    assistant, first, second = cursor.messages[2:]
    assert [c["id"] for c in assistant["tool_calls"]] == ["c1", "c2"]
    assert (first["tool_call_id"], json.loads(first["content"])) == ("c1", {"length": 11})
    assert (second["tool_call_id"], json.loads(second["content"])) == ("c2", {"value": 4})
    assert cursor.action is None and cursor.next_action == "model"


@pytest.fixture
def mid_batch():
    """A checkpoint after the first of two calls in turn one."""
    claim = SimpleNamespace(spec=SimpleNamespace(instructions="Count.", version=uuid4()), input={"text": "abc"},
                            tenant=uuid4(), run=uuid4())
    batch = reply(calls("text_length", "calculator")).action(2)
    first, second = (c.model_dump() for c in batch.calls)
    step = uuid4()
    boundary = {"schema_version": 1, "agent_version_id": claim.spec.version, "step_id": step,
                "step_ordinal": 2, "ordinal": 2, "kind": "tool", "status": "completed", "next_ordinal": 3,
                "next_action": "tool", "model_status": "completed", "model_ordinal": 1,
                "model_result": batch.model_dump(), "proposal": first, "result": {"length": 14},
                "event_kind": "run.checkpoint", "event_payload": {"step_id": str(step), "next_action": "tool"},
                "messages": initial(claim).messages}
    tool = lambda ordinal, proposal, result: {"ordinal": ordinal, "kind": "tool", "status": "completed",
                                               "proposal": proposal, "result": result, "accounted": False}
    return claim, boundary, tool(2, first, {"length": 14}), tool(3, second, {"value": 4})


def restored(claim, boundary, ledger):
    first, rest = Mock(), Mock()
    first.mappings.return_value.first.return_value = boundary
    rest.mappings.return_value.all.return_value = ledger
    db = AsyncMock()
    db.execute.side_effect = [first, rest]
    return asyncio.run(restore(db, claim))


def test_mid_batch_checkpoint_resumes_at_the_next_call(mid_batch):
    claim, boundary, first, _ = mid_batch
    cursor = restored(claim, boundary, [first])
    assert (cursor.ordinal, cursor.next_action, cursor.pending_call.name) == (3, "tool", "calculator")
    assert cursor.results == [{"length": 14}] and len(cursor.messages) == 2


def test_completed_batch_restores_the_whole_turn(mid_batch):
    claim, boundary, first, second = mid_batch
    cursor = restored(claim, boundary, [first, second])
    assert (cursor.ordinal, cursor.next_action) == (4, "model")
    assert [m["role"] for m in cursor.messages] == ["system", "user", "assistant", "tool", "tool"]


def test_mid_batch_checkpoint_without_its_step_is_inconsistent(mid_batch):
    claim, boundary, _, _ = mid_batch
    with pytest.raises(ModelFailure, match="inconsistent_step_history"):
        restored(claim, boundary, [])


def test_limits_default_to_one_call_per_turn_and_cap_at_eight():
    base = {"instructions": "x", "provider": "mock", "model": "deterministic",
            "limits": {"max_steps": 4, "max_tokens": 100, "timeout_seconds": 10}}
    assert VersionInput(**base).limits.max_tool_calls_per_turn == 1
    for bad in (0, 9, "2"):
        with pytest.raises(ValidationError):
            VersionInput(**{**base, "limits": {**base["limits"], "max_tool_calls_per_turn": bad}})
