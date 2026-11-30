"""A webhook receiver used only in the disposable test network. It records every delivery as received.

POST /ok and paths under it, such as /ok/budget, answer 204. /gone answers 410, and any other path
answers 500 the first time it sees a webhook-id and 200 after that. GET /received returns the recorded
deliveries for the checks to verify.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

received = []
seen = set()
lock = Lock()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        message = self.headers.get("webhook-id", "")
        with lock:
            received.append({"path": self.path, "body": raw.decode("utf-8"), "host": self.headers.get("Host"),
                             "headers": {k.lower(): v for k, v in self.headers.items() if k.lower().startswith("webhook-")}})
            first = (self.path, message) not in seen
            seen.add((self.path, message))
        if self.path == "/ok" or self.path.startswith("/ok/"):
            status = 204
        else:
            status = 410 if self.path == "/gone" else 500 if first else 200
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        with lock:
            data = json.dumps(received).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("", 9100), Handler).serve_forever()
