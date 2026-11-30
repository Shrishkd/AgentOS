"""Webhook signing, receiver rules, retry timing, payloads and the HTTP attempt."""
import asyncio
import base64
import hashlib
import hmac
import json
import socket
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from agentos import webhooks
from agentos.config import WebhookSettings, webhook_hosts
from agentos.webhooks import (DeliveryError, HostNotAllowed, MAX_ATTEMPTS, RETRY_DELAYS, Target, body,
                              checked_address, new_secret, next_delay, post, retry_after, run_data, secret_key, sign,
                              target)

REAL_CLIENT = httpx.AsyncClient


@pytest.fixture(autouse=True)
def hosts(monkeypatch):
    monkeypatch.setenv("AGENTOS_WEBHOOK_HOSTS", "hooks.example.com,both.example.com")
    monkeypatch.setenv("AGENTOS_WEBHOOK_LOCAL_HOSTS", "hooks.internal.test,both.example.com")
    webhook_hosts.cache_clear()
    yield
    webhook_hosts.cache_clear()


def reply(status, **headers):
    # A streamed reply, as a real server sends: post() reads at most a few KiB of it.
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(b"ok"))


def records(*addresses):
    return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 0, "", (a, 443)) for a in addresses]


def test_signature_matches_the_standard_webhooks_vector():
    # The published example: any Standard Webhooks library verifies what AgentOS sends.
    secret = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
    assert (sign([secret], "msg_p5jXN8AQM9LWM0D4loKWxJek", 1614265330, b'{"test": 2432232314}')
            == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=")


def test_rotation_signs_with_every_valid_secret():
    first, second = new_secret(), new_secret()
    header = sign([first, second], "abc", 1700000000, b"{}")
    signatures = header.split(" ")
    assert len(signatures) == 2 and all(s.startswith("v1,") for s in signatures)
    for secret, signature in zip([first, second], signatures):
        digest = hmac.new(secret_key(secret), b"abc.1700000000.{}", hashlib.sha256).digest()
        assert signature == "v1," + base64.b64encode(digest).decode()


def test_secrets_are_random_whsec_values():
    secret = new_secret()
    assert secret.startswith("whsec_") and len(secret_key(secret)) == 32 and secret != new_secret()
    for bad in ("MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", "whsec_not base64!", "whsec_" + base64.b64encode(b"short").decode()):
        with pytest.raises(ValueError):
            secret_key(bad)


def test_public_receivers_use_https_on_443():
    assert target("https://hooks.example.com/agentos?team=ops") == Target(
        "https://hooks.example.com/agentos?team=ops", "https", "hooks.example.com", 443, False)
    assert target("https://hooks.example.com:443/x").port == 443
    for url in ("http://hooks.example.com/x", "https://hooks.example.com:8443/x"):
        with pytest.raises(ValueError, match="https:// on port 443"):
            target(url)


def test_local_receivers_may_use_http_and_any_port():
    local = target("http://hooks.internal.test:9100/ok")
    assert (local.scheme, local.port, local.local, local.authority) == ("http", 9100, True, "hooks.internal.test:9100")
    assert target("https://hooks.internal.test/x").authority == "hooks.internal.test"
    # A name on both lists is local.
    assert target("http://both.example.com:8080/").local


def test_receiver_urls_are_checked_before_the_allow_list():
    with pytest.raises(HostNotAllowed, match="other.example.com"):
        target("https://other.example.com/hook")
    for url in ("https://user:pass@hooks.example.com/x", "https://hooks.example.com/x#frag", "ftp://hooks.example.com/",
                "https://HOOKS.example.com/x", "https://hooks.example.com/a b", "https://hooks.example.com/\\x",
                "https://hooks.example.com:/x", "https://hooks.example.com:99999/x", "https://hooks.example.com/ü",
                "https://[::1]/x", "https://10.0.0.5/x"):
        with pytest.raises(ValueError):
            target(url)


def test_webhook_host_settings_are_dns_names():
    for value in ("10.0.0.1", "Hooks.example.com", "localhost", "*.example.com"):
        with pytest.raises(ValidationError):
            WebhookSettings(webhook_hosts=value)
        with pytest.raises(ValidationError):
            WebhookSettings(webhook_local_hosts=value)


def test_public_receivers_resolve_only_to_public_addresses():
    assert checked_address(records("93.184.216.34"), local=False) == "93.184.216.34"
    for answer in (["10.0.0.5"], ["93.184.216.34", "192.168.1.4"], ["100.64.0.1"], ["fd00::5"], []):
        with pytest.raises(DeliveryError, match="webhook_destination_denied"):
            checked_address(records(*answer), local=False)


def test_local_receivers_may_be_private_but_never_special():
    assert checked_address(records("10.0.0.5", "fd00::5"), local=True) == "10.0.0.5"
    for address in ("127.0.0.1", "169.254.169.254", "::1", "fe80::1", "0.0.0.0", "224.0.0.1", "::ffff:10.0.0.5"):
        with pytest.raises(DeliveryError, match="webhook_destination_denied"):
            checked_address(records(address), local=True)


def test_retries_back_off_over_about_three_days():
    for attempt, base in enumerate(RETRY_DELAYS, 1):
        assert base * 0.9 <= next_delay(attempt) <= base * 1.1
    assert next_delay(MAX_ATTEMPTS) is None
    assert 3 < sum(RETRY_DELAYS) / 86400 < 3.5
    # A receiver's Retry-After postpones the next attempt, up to the longest delay.
    assert next_delay(1, asked=120) == 120
    assert next_delay(1, asked=10 ** 9) == RETRY_DELAYS[-1]


def test_retry_after_reads_seconds_and_dates():
    assert retry_after("30") == 30
    assert 50 <= retry_after(format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)) <= 61
    assert retry_after(format_datetime(datetime.now(UTC) - timedelta(hours=1), usegmt=True)) == 0
    for value in (None, "", "soon", "-5"):
        assert retry_after(value) is None


RUN = {"id": uuid4(), "agent_id": uuid4(), "agent_name": "Support triage", "agent_version_id": uuid4(),
       "created_at": datetime(2026, 11, 30, 9, 0, tzinfo=UTC), "failure_reason": "tool_timeout",
       "output": {"answer": "Done."}}


def test_payloads_name_the_run_and_its_outcome():
    tenant = uuid4()
    finished = run_data("run.succeeded", tenant, RUN, [], include_output=False)
    assert finished == {"tenant_id": str(tenant), "run": {
        "id": str(RUN["id"]), "status": "SUCCEEDED", "agent_id": str(RUN["agent_id"]), "agent_name": "Support triage",
        "agent_version_id": str(RUN["agent_version_id"]), "created_at": "2026-11-30T09:00:00Z", "failure_reason": None}}
    assert run_data("run.succeeded", tenant, RUN, [], include_output=True)["run"]["output"] == {"answer": "Done."}
    assert run_data("run.failed", tenant, RUN, [], include_output=True)["run"] | {} == {
        **finished["run"], "status": "FAILED", "failure_reason": "tool_timeout"}
    assert run_data("run.timed_out", tenant, RUN, [], False)["run"]["status"] == "TIMED_OUT"
    assert run_data("run.cancelled", tenant, RUN, [], False)["run"]["failure_reason"] is None


def test_large_output_is_left_out_and_marked():
    big = {**RUN, "output": {"text": "x" * (webhooks.OUTPUT_BYTES + 1)}}
    run = run_data("run.succeeded", uuid4(), big, [], include_output=True)["run"]
    assert run["output"] is None and run["output_omitted"] is True


def test_approval_waits_list_what_needs_review():
    approval = {"id": uuid4(), "tool_name": "save_report", "risk": "high",
                "expires_at": datetime(2026, 11, 30, 10, 0, tzinfo=UTC)}
    data = run_data("run.waiting_for_approval", uuid4(), RUN, [approval], False)
    assert data["run"]["status"] == "WAITING_FOR_APPROVAL"
    assert data["approvals"] == [{"id": str(approval["id"]), "tool_name": "save_report", "risk": "high",
                                  "expires_at": "2026-11-30T10:00:00Z"}]


def test_body_is_compact_standard_webhooks_json():
    sent = body("run.succeeded", datetime(2026, 11, 30, 9, 0, 1, 500000, tzinfo=UTC), {"note": "é"})
    assert sent == '{"type":"run.succeeded","timestamp":"2026-11-30T09:00:01.500000Z","data":{"note":"é"}}'.encode()


def attempt(monkeypatch, destination, respond, answer=("93.184.216.34",)):
    seen = []

    def handle(request):
        seen.append(request)
        return respond(request)

    async def main():
        resolve = AsyncMock(return_value=records(*answer))
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handle), **kw))
        return await post(target(destination), b'{"type":"webhook.test"}', {"webhook-id": "abc"})
    return asyncio.run(main()), seen


def test_an_attempt_posts_to_the_checked_address(monkeypatch):
    status, seen = attempt(monkeypatch, "https://hooks.example.com/agentos?team=ops",
                           lambda request: reply(204))
    request, = seen
    assert status == 204 and request.method == "POST"
    assert str(request.url) == "https://93.184.216.34/agentos?team=ops"
    assert request.headers["host"] == "hooks.example.com"
    assert request.extensions["sni_hostname"] == "hooks.example.com"
    assert (request.headers["content-type"], request.headers["webhook-id"]) == ("application/json", "abc")
    assert json.loads(request.content) == {"type": "webhook.test"}


def test_local_http_attempts_keep_the_port(monkeypatch):
    _, seen = attempt(monkeypatch, "http://hooks.internal.test:9100/ok", lambda request: reply(200),
                      answer=("172.18.0.4",))
    assert str(seen[0].url) == "http://172.18.0.4:9100/ok"
    assert seen[0].headers["host"] == "hooks.internal.test:9100" and "sni_hostname" not in seen[0].extensions


@pytest.mark.parametrize("status, headers, code, wait", [
    (500, {}, "webhook_http_status", None),
    (503, {"retry-after": "90"}, "webhook_http_status", 90),
    (302, {"location": "https://elsewhere.example.com/"}, "webhook_http_status", None),
    (410, {}, "receiver_gone", None),
])
def test_other_answers_fail_the_attempt(monkeypatch, status, headers, code, wait):
    with pytest.raises(DeliveryError) as failure:
        attempt(monkeypatch, "https://hooks.example.com/x", lambda request: reply(status, **headers))
    assert (failure.value.code, failure.value.status, failure.value.retry_after) == (code, status, wait)


def test_a_private_answer_for_a_public_host_is_never_contacted(monkeypatch):
    seen = []
    with pytest.raises(DeliveryError, match="webhook_destination_denied"):
        _, seen = attempt(monkeypatch, "https://hooks.example.com/x", lambda request: reply(200),
                          answer=("10.1.2.3",))
    assert seen == []


@pytest.mark.parametrize("error, code", [(httpx.ConnectTimeout("slow"), "webhook_timeout"),
                                         (httpx.ConnectError("refused"), "webhook_unavailable")])
def test_network_failures_have_codes(monkeypatch, error, code):
    def fail(request):
        raise error
    with pytest.raises(DeliveryError, match=code):
        attempt(monkeypatch, "https://hooks.example.com/x", fail)
