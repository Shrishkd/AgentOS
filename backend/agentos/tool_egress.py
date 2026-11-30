"""Bounded HTTPS requests to allowed public origins, with DNS pinning and hostname verification."""
import asyncio
import ipaddress
import json
import socket
from contextlib import asynccontextmanager
from typing import NamedTuple
from urllib.parse import urlencode, urlsplit

import httpx

from .config import tool_hosts
from .providers import ModelFailure, compact

RESEARCH_AGENT = "AgentOS/0.1 (bounded research tool)"
WORKSPACE_AGENT = "AgentOS/0.1 (workspace HTTP tool)"
REDACTED = "[secret]"


def destination(url, host):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc not in {host, host + ":443"}
                or parsed.fragment or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url)
                or "\\" in url):
            raise ValueError()
        return httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise ModelFailure("tool_destination_denied") from None


def public_ip(records):
    addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)
                            or getattr(ip, "teredo", None) for ip in addresses):
        raise ModelFailure("tool_destination_denied")
    return str(addresses[0])


def only_ok(status):
    if status in (502, 503, 504):
        raise ModelFailure("tool_http_busy")
    if status != 200:
        raise ModelFailure("tool_http_response")


class Exchange(NamedTuple):
    status: int
    headers: httpx.Headers
    text: str

    @property
    def media(self) -> str:
        return self.headers.get("content-type", "").split(";", 1)[0].strip().lower()


class Connection:
    """Requests to one host over a client pinned to an address checked once for this connection."""

    def __init__(self, client: httpx.AsyncClient, host: str, address: str):
        self.client, self.host, self.address = client, host, address

    async def send(self, method, url, limit, accept=only_ok, content=None, headers=None, done=None) -> Exchange:
        """accept(status) runs before the body is read. done(body) may end the read early, as when
        a server leaves a stream open after the reply the caller needs."""
        target = destination(url, self.host).copy_with(host=self.address)
        sent = {"User-Agent": RESEARCH_AGENT, **(headers or {}), "Host": self.host, "Accept-Encoding": "identity"}
        async with self.client.stream(method, target, content=content, headers=sent,
                                      extensions={"sni_hostname": self.host}) as reply:
            accept(reply.status_code)
            if reply.headers.get("content-encoding", "identity") != "identity":
                raise ModelFailure("tool_http_response")
            data = bytearray()
            async for chunk in reply.aiter_raw(chunk_size=4096):
                data.extend(chunk)
                if len(data) > limit:
                    raise ModelFailure("tool_output_too_large")
                if done is not None and done(data):
                    break
            decoded = data.decode("utf-8")
            if "\x00" in decoded:
                raise ModelFailure("tool_http_response")
            return Exchange(reply.status_code, reply.headers, decoded)


@asynccontextmanager
async def network_failures():
    """Map transport failures to tool failure codes."""
    try:
        yield
    except (TimeoutError, httpx.TimeoutException):
        raise ModelFailure("tool_timeout") from None
    except (OSError, httpx.RequestError, UnicodeError):
        raise ModelFailure("tool_http_unavailable") from None


@asynccontextmanager
async def pinned(host, timeout=5):
    """A connection to a validated public address of host, verified by TLS against the name."""
    async with network_failures():
        records = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        address = public_ip(records)
        # One client per caller prevents reuse across TLS hostnames sharing an address.
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client:
            yield Connection(client, host, address)


async def exchange(method, url, host, limit, accept=only_ok, content=None, headers=None) -> Exchange:
    """One request to a public address of host."""
    destination(url, host)
    async with pinned(host) as connection:
        async with network_failures():
            return await connection.send(method, url, limit, accept, content, headers)


async def fetch(url, host, limit):
    return (await exchange("GET", url, host, limit)).text


async def search(query):
    params = urlencode({"action": "query", "list": "search", "srsearch": query, "srlimit": 5,
                        "srprop": "", "format": "json"})
    raw = await fetch("https://en.wikipedia.org/w/api.php?" + params, "en.wikipedia.org", 32768)
    try:
        items = json.loads(raw)["query"]["search"]
        titles = [item["title"] for item in items[:5]]
        if any(not isinstance(title, str) or "\x00" in title for title in titles):
            raise ValueError()
        for title in titles:
            title.encode("utf-8")
        return {"titles": titles}
    except (TypeError, ValueError, KeyError, RecursionError):
        raise ModelFailure("tool_http_response") from None


SUMMARY_CHARS = 4000


async def summary(title):
    """The plain-text introduction of one article, following redirects within Wikipedia."""
    params = urlencode({"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1, "redirects": 1,
                        "titles": title, "format": "json", "formatversion": 2})
    raw = await fetch("https://en.wikipedia.org/w/api.php?" + params, "en.wikipedia.org", 65536)
    try:
        page, = json.loads(raw)["query"]["pages"]
        if page.get("missing") or page.get("invalid"):
            return {"title": title, "found": False}
        title, text = page["title"], page["extract"]
        if not isinstance(title, str) or not isinstance(text, str) or "\x00" in text + title:
            raise ValueError()
        text = text.strip()
        return {"title": title, "found": True, "summary": text[:SUMMARY_CHARS],
                "truncated": len(text) > SUMMARY_CHARS}
    except (TypeError, ValueError, KeyError, RecursionError, AttributeError):
        raise ModelFailure("tool_http_response") from None


def allowed(host):
    """The operator's allow-list is checked when a call is authorized and again when it is sent."""
    if host not in tool_hosts():
        raise ModelFailure("tool_destination_denied")


def answer_or_client_error(status):
    # A 4xx answer such as 404 tells the model something useful; overload and server faults do not.
    if status in (429, 502, 503, 504):
        raise ModelFailure("tool_http_busy")
    if not (200 <= status < 300 or 400 <= status < 500):
        raise ModelFailure("tool_http_response")


def storable(value):
    """JSON from a service must be storable as PostgreSQL jsonb: no NUL characters or lone surrogates."""
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError()
        value.encode("utf-8")
    elif isinstance(value, dict):
        for key, item in value.items():
            storable(key)
            storable(item)
    elif isinstance(value, list):
        for item in value:
            storable(item)
    return value


def reject_constant(name):
    raise ValueError(name)


async def call(spec, args, limit, key, credential=None):
    """Send one workspace-defined HTTP tool call. key identifies the step, for services that deduplicate.

    credential is the opened workspace secret the definition names, sent as it asks. A service that
    echoes it back gets it replaced, so it never reaches the model or the step history.
    """
    allowed(spec.host)
    url, body = spec.request(args.model_dump(), credential)
    headers = {"User-Agent": WORKSPACE_AGENT, "Accept": "application/json, text/plain;q=0.9, */*;q=0.5"}
    if credential is not None and spec.auth is not None:
        headers.update(spec.auth.headers(credential))
    content = None
    if body is not None:
        content = compact(body).encode()
        headers.update({"Content-Type": "application/json", "Idempotency-Key": str(key)})
    reply = await exchange(spec.method, url, spec.host, limit, answer_or_client_error, content, headers)
    text = reply.text.replace(credential, REDACTED) if credential else reply.text
    if reply.media == "application/json" or reply.media.endswith("+json"):
        try:
            return {"status": reply.status, "body": storable(json.loads(text, parse_constant=reject_constant))}
        except (ValueError, RecursionError, UnicodeError):
            raise ModelFailure("tool_http_response") from None
    return {"status": reply.status, "body": text}
