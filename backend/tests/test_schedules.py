from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from agentos.schedules import next_time, submission_key
from agentos.schedules_api import ScheduleChange, ScheduleInput

AGENT = uuid4()


def schedule(**changes):
    return ScheduleInput.model_validate({"name": "Morning digest", "agent_id": str(AGENT), "cron": "0 9 * * 1-5",
                                         "timezone": "Asia/Kolkata", **changes})


def test_a_schedule_defaults_to_skipping_overlaps_and_following_the_newest_version():
    created = schedule(cron="  0   9 * *  1-5 ")
    assert created.cron == "0 9 * * 1-5" and created.agent_version_id is None
    assert (created.overlap, created.priority, created.enabled, created.input) == ("skip", 0, True, {})


@pytest.mark.parametrize("changes,reason", [
    ({"cron": "0 9 * *"}, "five fields"),
    ({"cron": "0 0 30 2 *"}, "never runs"),
    ({"timezone": "Asia/Mumbai"}, "IANA"),
    ({"timezone": "localtime"}, "IANA"),
    ({"priority": 10}, None),
    ({"overlap": "queue"}, None),
    ({"input": {"text": "x" * 262144}}, "256 KiB"),
    ({"name": " "}, None),
    ({"every": "day"}, None),
])
def test_invalid_schedules_are_refused(changes, reason):
    with pytest.raises(ValidationError, match=reason):
        schedule(**changes)


def test_a_change_sends_at_least_one_field_and_only_the_version_may_be_null():
    assert ScheduleChange.model_validate({"agent_version_id": None}).model_fields_set == {"agent_version_id"}
    assert ScheduleChange.model_validate({"cron": " */15  * * * *"}).cron == "*/15 * * * *"
    for wrong in ({}, {"name": None}, {"enabled": None}, {"input": [1]}):
        with pytest.raises(ValidationError):
            ScheduleChange.model_validate(wrong)


def test_each_scheduled_time_has_its_own_submission_key():
    schedule_id = uuid4()
    first, second = datetime(2026, 12, 7, 3, 30, tzinfo=UTC), datetime(2026, 12, 8, 3, 30, tzinfo=UTC)
    assert submission_key(schedule_id, first) == f"schedule:{schedule_id}:2026-12-07T03:30:00+00:00"
    assert submission_key(schedule_id, first) != submission_key(schedule_id, second)
    assert len(submission_key(schedule_id, first)) <= 128
    assert next_time("0 9 * * 1-5", "Asia/Kolkata", first) == second
