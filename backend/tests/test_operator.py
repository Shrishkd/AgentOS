"""Local development tokens: how long they last."""
from datetime import UTC, datetime, timedelta

import pytest

from agentos.operator import TOKEN_MINUTES, token_expiry

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def test_local_tokens_last_30_minutes_unless_configured():
    assert token_expiry(NOW, {}) == NOW + timedelta(minutes=30)
    # An empty value counts as unset, as it does for the Compose default.
    assert token_expiry(NOW, {TOKEN_MINUTES: ""}) == NOW + timedelta(minutes=30)
    assert token_expiry(NOW, {TOKEN_MINUTES: "480"}) == NOW + timedelta(hours=8)
    assert token_expiry(NOW, {TOKEN_MINUTES: " 480 "}) == NOW + timedelta(hours=8)


@pytest.mark.parametrize("value", ["0", "-5", "8h", "4.5", "99999999999999"])
def test_unusable_lifetimes_stop_with_a_clear_message(value):
    with pytest.raises(SystemExit, match=f"{TOKEN_MINUTES} must be a positive whole number of minutes"):
        token_expiry(NOW, {TOKEN_MINUTES: value})
