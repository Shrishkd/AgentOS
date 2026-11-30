"""Signed webhooks for run and budget events, in the Standard Webhooks format.

Each webhook has its own signing secret. The API shows it to the administrator once and seals it to the
workers' key like a workspace secret, so the API can create a secret but never read it back. A delivery
is queued in the transaction that changes the run, and a worker sends it later with retries.

Every attempt carries the headers webhook-id (the same on every retry), webhook-timestamp and
webhook-signature: "v1," and the base64 HMAC-SHA256 of "{id}.{timestamp}.{body}", keyed by the decoded
secret. While a rotated secret is still valid, the header holds a signature for each secret.
"""
import asyncio
import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import random
import secrets as tokens
import socket
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from .config import webhook_hosts
from .domain import State

RUN_EVENTS = ("run.succeeded", "run.failed", "run.cancelled", "run.timed_out", "run.waiting_for_approval")
# A budget event's body is written when it is queued, since it describes the month, not a run.
BUDGET_EVENTS = ("budget.threshold_reached", "budget.limit_reached")
EVENTS = RUN_EVENTS + BUDGET_EVENTS
TEST_EVENT = "webhook.test"
STATE_EVENTS = {State.SUCCEEDED: "run.succeeded", State.FAILED: "run.failed", State.CANCELLED: "run.cancelled",
                State.TIMED_OUT: "run.timed_out", State.WAITING_FOR_APPROVAL: "run.waiting_for_approval"}
SECRET_PREFIX = "whsec_"
SECRET_BYTES = 32
# The delay before each retry, after the specification's example: about three days in all.
RETRY_DELAYS = (5, 300, 1800, 7200, 18000, 36000, 50400, 72000, 86400)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
TIMEOUT_SECONDS = 15
# Bodies stay small, as the specification recommends. Larger run output is left out and marked.
OUTPUT_BYTES = 16384
REPLY_BYTES = 4096
USER_AGENT = "AgentOS/0.1 (webhooks)"


class HostNotAllowed(ValueError):
    """The URL is well formed, but the operator has not allowed its host."""


class DeliveryError(Exception):
    def __init__(self, code: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(code)
        self.code, self.status, self.retry_after = code, status, retry_after


def new_secret() -> str:
    return SECRET_PREFIX + base64.b64encode(tokens.token_bytes(SECRET_BYTES)).decode()


def secret_key(secret: str) -> bytes:
    if not secret.startswith(SECRET_PREFIX):
        raise ValueError("A signing secret starts with whsec_")
    try:
        key = base64.b64decode(secret[len(SECRET_PREFIX):], validate=True)
    except binascii.Error:
        raise ValueError("A signing secret is base64 after whsec_") from None
    if not 24 <= len(key) <= 64:
        raise ValueError("A signing secret holds 24 to 64 bytes")
    return key


def sign(secrets: list[str], message_id: str, timestamp: int, body: bytes) -> str:
    """The webhook-signature header: one v1 signature per secret, separated by spaces."""
    content = f"{message_id}.{timestamp}.".encode() + body
    return " ".join("v1," + base64.b64encode(hmac.new(secret_key(secret), content, hashlib.sha256).digest()).decode()
                    for secret in secrets)


@dataclass(frozen=True)
class Target:
    url: str
    scheme: str
    host: str
    port: int
    local: bool

    @property
    def authority(self) -> str:
        return self.host if self.port == (443 if self.scheme == "https" else 80) else f"{self.host}:{self.port}"


def target(url: str) -> Target:
    """Check a receiver URL against the operator's lists. ValueError explains a malformed URL."""
    if (not url.isascii() or len(url) > 2048 or "\\" in url
            or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
        raise ValueError("Use a plain URL without spaces, backslashes or non-ASCII characters")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("The URL has an invalid port") from None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("Use an http:// or https:// URL with a host name")
    if parts.username is not None or parts.password is not None or parts.fragment or "#" in url:
        raise ValueError("Leave credentials and fragments out of the URL")
    host = parts.hostname
    if parts.netloc != parts.netloc.lower() or parts.netloc.endswith(":"):
        raise ValueError("Write the host name in lowercase, with a port only if it has digits")
    public, local = webhook_hosts()
    if host in local:
        return Target(url, parts.scheme, host, port or (443 if parts.scheme == "https" else 80), True)
    if host not in public:
        raise HostNotAllowed(host)
    if parts.scheme != "https" or port not in (None, 443):
        raise ValueError("Public webhook receivers must use https:// on port 443")
    return Target(url, "https", host, 443, False)


def checked_address(records, local: bool) -> str:
    """The first resolved address, after every address passes. Local receivers may be private."""
    addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    for ip in addresses:
        special = (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved
                   or getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None) or getattr(ip, "teredo", None))
        if special or (not local and not ip.is_global):
            raise DeliveryError("webhook_destination_denied")
    if not addresses:
        raise DeliveryError("webhook_destination_denied")
    return str(addresses[0])


def retry_after(value: str | None) -> float | None:
    """Seconds from a Retry-After header, as a number of seconds or an HTTP date."""
    if not value:
        return None
    value = value.strip()
    if value.isdecimal():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def next_delay(attempts: int, asked: float | None = None) -> float | None:
    """Seconds until the next attempt after this many attempts, or None when delivery should stop."""
    if attempts >= MAX_ATTEMPTS:
        return None
    base = RETRY_DELAYS[attempts - 1]
    delay = base * random.uniform(0.9, 1.1)
    if asked is not None:
        delay = max(delay, min(asked, RETRY_DELAYS[-1]))
    return delay


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def body(event: str, occurred_at: datetime, data: dict) -> bytes:
    """The exact bytes that are signed and sent, kept so retries resend them unchanged."""
    return json.dumps({"type": event, "timestamp": timestamp(occurred_at), "data": data},
                      ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def run_data(event: str, tenant, run: dict, approvals: list[dict], include_output: bool) -> dict:
    """The event's data: the run's identity and outcome, and for approval waits what needs review."""
    data = {"tenant_id": str(tenant), "run": {
        "id": str(run["id"]), "status": event.removeprefix("run.").upper(),
        "agent_id": str(run["agent_id"]), "agent_name": run["agent_name"],
        "agent_version_id": str(run["agent_version_id"]), "created_at": timestamp(run["created_at"]),
        "failure_reason": run["failure_reason"] if event in ("run.failed", "run.timed_out") else None}}
    if event == "run.succeeded" and include_output:
        size = len(json.dumps(run["output"], ensure_ascii=False, separators=(",", ":")).encode())
        if size <= OUTPUT_BYTES:
            data["run"]["output"] = run["output"]
        else:
            data["run"]["output"], data["run"]["output_omitted"] = None, True
    if event == "run.waiting_for_approval":
        data["approvals"] = [{"id": str(a["id"]), "tool_name": a["tool_name"], "risk": a["risk"],
                              "expires_at": timestamp(a["expires_at"])} for a in approvals]
    return data


def test_data(tenant, webhook_id) -> dict:
    return {"tenant_id": str(tenant), "webhook_id": str(webhook_id),
            "message": "A test event from AgentOS. Your endpoint received and can verify it."}


async def post(destination: Target, payload: bytes, headers: dict[str, str]) -> int:
    """POST once to a checked address of the receiver and return its 2xx status.

    The connection is pinned to the address that passed the checks, TLS is verified against the host
    name, redirects are not followed and at most a few KiB of the reply are read.
    """
    sent = {**headers, "Host": destination.authority, "Content-Type": "application/json",
            "User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            records = await asyncio.get_running_loop().getaddrinfo(destination.host, destination.port,
                                                                   type=socket.SOCK_STREAM)
            address = checked_address(records, destination.local)
            url = httpx.URL(destination.url).copy_with(host=address)
            extensions = {"sni_hostname": destination.host} if destination.scheme == "https" else {}
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                         timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=5)) as client:
                async with client.stream("POST", url, content=payload, headers=sent, extensions=extensions) as reply:
                    read = 0
                    async for chunk in reply.aiter_raw(chunk_size=1024):
                        read += len(chunk)
                        if read >= REPLY_BYTES:
                            break
                    status, wait = reply.status_code, retry_after(reply.headers.get("retry-after"))
    except DeliveryError:
        raise
    except (TimeoutError, httpx.TimeoutException):
        raise DeliveryError("webhook_timeout") from None
    except (OSError, httpx.RequestError, UnicodeError, ValueError):
        raise DeliveryError("webhook_unavailable") from None
    if 200 <= status < 300:
        return status
    raise DeliveryError("receiver_gone" if status == 410 else "webhook_http_status", status, wait)
