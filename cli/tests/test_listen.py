"""Signature checks and the local receiver behind agentos listen."""
import base64
import hashlib
import hmac
import io
import json
import threading
from time import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from agentos_cli.listen import Receiver, describe, printer, verify

SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
VECTOR = {"webhook-id": "msg_p5jXN8AQM9LWM0D4loKWxJek", "webhook-timestamp": "1614265330",
          "webhook-signature": "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="}
BODY = b'{"test": 2432232314}'


def signed(secret, body, message="msg_1", stamp=None):
    stamp = str(int(time()) if stamp is None else stamp)
    key = base64.b64decode(secret.removeprefix("whsec_"))
    digest = hmac.new(key, f"{message}.{stamp}.".encode() + body, hashlib.sha256).digest()
    return {"webhook-id": message, "webhook-timestamp": stamp, "webhook-signature": "v1," + base64.b64encode(digest).decode()}


def test_the_standard_webhooks_vector_verifies():
    assert verify(SECRET, VECTOR, BODY, now=1614265330)
    assert verify(SECRET, VECTOR, BODY, now=1614265330 + 299)


def test_tampering_staleness_and_other_secrets_fail():
    assert not verify(SECRET, VECTOR, BODY.replace(b"2", b"3"), now=1614265330)
    assert not verify(SECRET, VECTOR, BODY, now=1614265330 + 301)
    assert not verify("whsec_" + base64.b64encode(b"x" * 32).decode(), VECTOR, BODY, now=1614265330)
    assert not verify(SECRET, {**VECTOR, "webhook-id": "msg_other"}, BODY, now=1614265330)
    for broken in ({}, {**VECTOR, "webhook-timestamp": "soon"}, {**VECTOR, "webhook-signature": "v2,abc"}):
        assert not verify(SECRET, broken, BODY, now=1614265330)


def test_any_listed_signature_may_match_during_rotation():
    header = "v1,bm90IHRoaXMgb25l " + VECTOR["webhook-signature"]
    assert verify(SECRET, {**VECTOR, "webhook-signature": header}, BODY, now=1614265330)


def test_descriptions_name_the_run_and_what_needs_review():
    assert describe({"type": "webhook.test", "data": {}}).startswith("webhook.test")
    line = describe({"type": "run.failed", "data": {"run": {"id": "1a2b3c4d-0000", "agent_name": "Triage",
                                                          "failure_reason": "tool_timeout"}}})
    assert "run 1a2b3c4d" in line and "Triage" in line and "(tool_timeout)" in line
    waiting = describe({"type": "run.waiting_for_approval", "data": {
        "run": {"id": "1a2b3c4d", "agent_name": "Ops"}, "approvals": [{"id": "ap-1", "tool_name": "save_report"}]}})
    assert "agentos approve ap-1" in waiting


def test_budget_alerts_say_how_much_is_spent():
    budget = {"period": "2026-12", "threshold_percent": 80, "monthly_limit_usd": "50", "spent_usd": "40.12",
              "enforcement": "notify", "resets_at": "2027-01-01T00:00:00Z"}
    line = describe({"type": "budget.threshold_reached", "data": {"budget": budget}})
    assert line.startswith("budget.threshold_reached") and "80% of $50: $40.12 spent in 2026-12" in line
    reached = describe({"type": "budget.limit_reached", "data": {"budget": {**budget, "threshold_percent": 100,
                                                                             "spent_usd": "50.01"}}})
    assert "$50.01 spent of the $50 limit" in reached and "refused" not in reached
    stopped = describe({"type": "budget.limit_reached", "data": {"budget": {**budget, "enforcement": "block"}}})
    assert "refused until 2027-01-01T00:00:00Z" in stopped


@pytest.fixture
def receiver():
    seen = []
    server = Receiver(("127.0.0.1", 0), "whsec_" + base64.b64encode(b"k" * 32).decode(),
                      lambda message, payload, valid, raw: seen.append((message, payload, valid)))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield server, seen
    server.shutdown()
    server.server_close()


def post(server, body, headers):
    request = Request(f"http://127.0.0.1:{server.server_address[1]}/", data=body, method="POST",
                      headers={"Content-Type": "application/json", **headers})
    try:
        with urlopen(request, timeout=5) as reply:
            return reply.status
    except HTTPError as error:
        return error.code


def test_the_receiver_acknowledges_only_verified_deliveries(receiver):
    server, seen = receiver
    body = json.dumps({"type": "webhook.test", "data": {}}).encode()
    assert post(server, body, signed(server.secret, body)) == 204
    assert post(server, body, signed(server.secret, body, stamp=int(time()) - 3600)) == 401
    assert post(server, body + b" ", signed(server.secret, body)) == 401
    assert [(m, valid) for m, _, valid in seen] == [("msg_1", True), ("msg_1", False), ("msg_1", False)]
    assert seen[0][1] == {"type": "webhook.test", "data": {}}


def test_the_printer_writes_lines_or_raw_json():
    out, err = io.StringIO(), io.StringIO()
    printer(False, out, err)("m", {"type": "webhook.test", "data": {}}, True, "{}")
    printer(True, out, err)("m", {"type": "webhook.test"}, True, '{"type":"webhook.test"}')
    printer(False, out, err)("m", None, False, "")
    lines = out.getvalue().splitlines()
    assert "webhook.test" in lines[0] and lines[1] == '{"type":"webhook.test"}'
    assert "rejected" in err.getvalue()
