"""A credential-free Chat Completions peer used only in the disposable test network."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from time import sleep
from uuid import uuid4

seen = set()
effects = {}
lock = Lock()


def route(payload):
    """Answer a routing call: choose the agent the request names, or none. Words in the request also
    make the router fail, so the checks can see words decide instead."""
    request = payload["messages"][-1]["content"].lower()
    if "router busy" in request:
        return 429, None
    if "router confused" in request:
        return 200, {"content": "It is sunny."}
    names = payload["tools"][0]["function"]["parameters"]["properties"]["agent"]["enum"]
    named = sorted((n for n in names if n.lower() in request), key=len, reverse=True)
    choice = named[0] if named else names[-1]
    arguments = json.dumps({"agent": choice, "reason": "The request names it." if named else "Nothing fits."})
    return 200, {"tool_calls": [{"id": "route_1", "type": "function",
                                 "function": {"name": "choose_agent", "arguments": arguments}}]}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/test/length":
            key = self.headers["Idempotency-Key"]
            with lock:
                if key not in effects:
                    effects[key] = (payload["text"], {"length": len(payload["text"])}, 0)
                original, result, calls = effects[key]
                assert original == payload["text"]
                effects[key] = (original, result, calls + 1)
            if calls == 0:
                sleep(1)  # The effect is committed before the client's read timeout.
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"result": result, "requests": calls + 1}).encode())
            return
        if self.path != "/v1/chat/completions" or payload["model"] != "fixture-model":
            self.send_error(400)
            return
        messages = payload["messages"]
        assert messages[0]["role"] == "system" and payload["max_completion_tokens"] > 0
        if payload.get("tools") and payload["tools"][0]["function"]["name"] == "choose_agent":
            status, message = route(payload)
            self.send_response(status)
            self.end_headers()
            if message is not None:
                reason = "tool_calls" if "tool_calls" in message else "stop"
                self.wfile.write(json.dumps({"choices": [{"message": message, "finish_reason": reason}],
                                             "usage": {"prompt_tokens": 40, "completion_tokens": 8}}).encode())
            return
        data = json.loads(messages[1]["content"])
        # A routed run's input is {"request": ...}, which has no mode and gets the plain answer.
        mode = data.get("mode", "plain")
        if mode == "backoff":
            self.send_response(429)
            self.send_header("Retry-After", "60")
            self.end_headers()
            return
        if mode == "retry":
            with lock:
                first = data["key"] not in seen
                seen.add(data["key"])
            if first:
                self.send_response(429)
                self.send_header("Retry-After", "0")
                self.end_headers()
                return
        if mode == "timeout":
            sleep(2)
        if mode == "long":
            sleep(0.5)
        if ((mode == "tool" and messages[-1]["role"] == "user") or
                (mode == "long" and sum(m["role"] == "tool" for m in messages) < 24)):
            assert payload["tools"][0]["function"]["name"] == "text_length"
            message = {"tool_calls": [{"id": "call_1", "type": "function",
                       "function": {"name": "text_length", "arguments": '{"text":"hello"}'}}]}
            reason = "tool_calls"
        elif mode == "tool":
            assert messages[-1]["tool_call_id"] == "call_1" and json.loads(messages[-1]["content"]) == {"length": 5}
            message, reason = {"content": "five"}, "stop"
        else:
            message, reason = {"content": "ok"}, "stop"
        result = {"choices": [{"message": message, "finish_reason": reason}],
                  "usage": {"prompt_tokens": 12, "completion_tokens": 4}}
        self.send_response(200)
        self.send_header("x-request-id", str(uuid4()))
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
