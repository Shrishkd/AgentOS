"""Receive AgentOS webhooks on this machine and verify each one, as a real receiver should.

The checks follow the Standard Webhooks specification: the signature is the base64 HMAC-SHA256 of
"{webhook-id}.{webhook-timestamp}.{body}" keyed by the decoded secret, any v1 signature in the header may
match, and a timestamp more than five minutes away from now is refused, so a captured delivery cannot be
replayed later.
"""
import base64
import binascii
import hashlib
import hmac
import json
import threading
from collections.abc import Callable
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import time

TOLERANCE_SECONDS = 300
MAX_BODY = 1 << 20


def verify(secret: str, headers, body: bytes, now: float | None = None) -> bool:
    message, stamp, signatures = (headers.get("webhook-id"), headers.get("webhook-timestamp"),
                                  headers.get("webhook-signature"))
    if not (message and stamp and signatures) or not stamp.isdecimal():
        return False
    if abs((time() if now is None else now) - int(stamp)) > TOLERANCE_SECONDS:
        return False
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except binascii.Error:
        return False
    expected = base64.b64encode(hmac.new(key, f"{message}.{stamp}.".encode() + body, hashlib.sha256).digest()).decode()
    return any(version == "v1" and hmac.compare_digest(value, expected)
               for version, _, value in (part.partition(",") for part in signatures.split(" ")))


def describe(payload: dict) -> str:
    """One line for a delivery: what happened, to which run and agent, or how much of the budget is spent."""
    kind, data = payload.get("type", "?"), payload.get("data") or {}
    if kind == "webhook.test":
        return "webhook.test  the endpoint receives and verifies deliveries"
    if kind.startswith("budget."):
        budget = data.get("budget") or {}
        spent, limit = budget.get("spent_usd", "?"), budget.get("monthly_limit_usd", "?")
        if kind == "budget.limit_reached":
            line = f"{kind:<25} ${spent} spent of the ${limit} limit for {budget.get('period', '')}"
            if budget.get("enforcement") == "block":
                line += f"\n{'':>36}runs of real models are refused until {budget.get('resets_at', 'the month ends')}"
            return line
        percent, month = budget.get("threshold_percent"), budget.get("period", "")
        return f"{kind:<25} {percent}% of ${limit}: ${spent} spent in {month}"
    run = data.get("run") or {}
    line = f"{kind:<25} run {str(run.get('id', ''))[:8]}  {run.get('agent_name', '')}"
    if run.get("failure_reason"):
        line += f"  ({run['failure_reason']})"
    for approval in data.get("approvals") or []:
        line += f"\n{'':>36}approve with: agentos approve {approval['id']}  ({approval['tool_name']})"
    return line


class Receiver(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, secret: str, report: Callable[[str, dict | None, bool, str], None]):
        super().__init__(address, Handler)
        self.secret, self.report, self.lock = secret, report, threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server: Receiver

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self.answer(413)
            return
        body = self.rfile.read(length)
        valid = verify(self.server.secret, self.headers, body)
        try:
            payload = json.loads(body) if valid else None
        except ValueError:
            payload, valid = None, False
        with self.server.lock:
            self.server.report(self.headers.get("webhook-id", ""), payload, valid, body.decode("utf-8", "replace"))
        # 204 acknowledges a genuine delivery; 401 makes AgentOS record a failure and retry.
        self.answer(204 if valid else 401)

    def answer(self, status: int):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def printer(as_json: bool, out, err) -> Callable[[str, dict | None, bool, str], None]:
    def report(message: str, payload: dict | None, valid: bool, raw: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        if not valid:
            print(f"{stamp}  rejected  a delivery whose signature or timestamp did not verify", file=err, flush=True)
        elif as_json:
            print(raw, file=out, flush=True)
        else:
            print(f"{stamp}  {describe(payload)}", file=out, flush=True)
    return report
