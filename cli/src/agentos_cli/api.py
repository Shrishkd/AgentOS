"""A small client for the AgentOS HTTP API, built on the standard library only."""
import json
import socket
from collections.abc import Iterator
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from . import __version__

USER_AGENT = f"agentos-cli/{__version__}"
TERMINAL = ("SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED")


class ApiError(Exception):
    """An error answer from the API, or no answer at all (status 0)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Api:
    def __init__(self, url: str, tenant: str, token: str, timeout: float = 30):
        self.url, self.tenant, self.token, self.timeout = url.rstrip("/"), tenant, token, timeout

    def address(self, path: str, query: dict | None = None) -> str:
        query = {k: v for k, v in (query or {}).items() if v is not None}
        return (f"{self.url}/v1/tenants/{quote(self.tenant, safe='')}{path}"
                + ("?" + urlencode(query) if query else ""))

    def open(self, method: str, path: str, body=None, query: dict | None = None, key: str | None = None,
             accept: str = "application/json", timeout: float | None = None, last_event: int | None = None):
        headers = {"Authorization": "Bearer " + self.token, "Accept": accept, "User-Agent": USER_AGENT}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        if last_event is not None:
            headers["Last-Event-ID"] = str(last_event)
        request = Request(self.address(path, query), data=data, headers=headers, method=method)
        try:
            return urlopen(request, timeout=timeout or self.timeout)
        except HTTPError as error:
            with error:
                try:
                    detail = json.load(error)["error"]
                    code, message = detail["code"], detail["message"]
                except (ValueError, KeyError, TypeError):
                    code, message = "http_error", f"The API answered HTTP {error.code}."
            raise ApiError(error.code, code, message) from None
        except (URLError, TimeoutError, ConnectionError, socket.timeout) as error:
            reason = getattr(error, "reason", error)
            raise ApiError(0, "unreachable", f"Cannot reach AgentOS at {self.url}: {reason}") from None

    def call(self, method: str, path: str, body=None, query: dict | None = None, key: str | None = None):
        with self.open(method, path, body, query, key) as reply:
            raw = reply.read()
        return json.loads(raw) if raw else None

    def get(self, path: str, **query):
        return self.call("GET", path, query=query)

    def post(self, path: str, body=None, key: str | None = None):
        return self.call("POST", path, body, key=key)

    def pages(self, path: str, limit: int | None = None, **query) -> Iterator[dict]:
        """Items of a cursor list, newest first, up to limit."""
        cursor, seen = None, 0
        while True:
            page = self.get(path, limit=100 if limit is None else min(100, limit - seen), cursor=cursor, **query)
            for item in page["items"]:
                yield item
                seen += 1
                if limit is not None and seen >= limit:
                    return
            cursor = page.get("next_cursor")
            if not cursor:
                return

    def submit(self, version_id: str, run_input: dict, priority: int = 0, key: str | None = None) -> dict:
        body = {"agent_version_id": version_id, "input": run_input, "priority": priority}
        return self.post("/runs", body, key=key or str(uuid4()))

    def events(self, run_id: str, after: int = 0, deadline: float | None = None,
               reconnects: int = 5) -> Iterator[dict]:
        """Run history events as they happen, until the run ends. Reconnects from the last event seen.

        deadline is a time.monotonic() value. Past it, TimeoutError is raised.
        """
        position, failures = after, 0
        while True:
            # The server sends a heartbeat every 15 seconds, so a minute of silence means a lost stream.
            wait = 60 if deadline is None else min(60, deadline - monotonic())
            if wait <= 0:
                raise TimeoutError("The run did not finish in time.")
            try:
                with self.open("GET", f"/runs/{run_id}/events", accept="text/event-stream", timeout=wait,
                               last_event=position) as stream:
                    data = []
                    for raw in stream:
                        line = raw.decode("utf-8").rstrip("\r\n")
                        if line.startswith("data:"):
                            data.append(line[5:].strip())
                        elif not line and data:
                            event = json.loads("\n".join(data))
                            data, failures = [], 0
                            position = event["seq"]
                            yield event
                # The server ends the stream once the run is terminal and fully sent.
                return
            except ApiError as error:
                if error.status != 0 or failures >= reconnects:
                    raise
            except (TimeoutError, ConnectionError, socket.timeout, OSError):
                if deadline is not None and monotonic() >= deadline:
                    raise TimeoutError("The run did not finish in time.") from None
                if failures >= reconnects:
                    raise ApiError(0, "unreachable", "The event stream kept disconnecting.") from None
            failures += 1
