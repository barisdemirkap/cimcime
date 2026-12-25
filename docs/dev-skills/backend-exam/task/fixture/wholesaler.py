"""Stand-in for the wholesaler (see WHOLESALER.md): python3 wholesaler.py [port]"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.answers = {}      # Idempotency-Key -> first answer
        self.received = []     # every request: {"key", "body"}

    def take(self, key, body):
        with self.lock:
            self.received.append({"key": key, "body": body})
            if key not in self.answers:
                bad = [x["isbn"] for x in body["lines"] if x["isbn"].startswith("999")]
                answer = {"reference": body["reference"]}
                if bad:
                    answer.update(status="rejected", reason=f"unknown ISBN {bad[0]}")
                else:
                    total = sum(999 * x["quantity"] for x in body["lines"])
                    answer.update(status="accepted", wholesaler_id=f"W-{len(self.answers) + 1:06d}", total_cents=total)
                self.answers[key] = answer
            return self.answers[key]


class Handler(BaseHTTPRequestHandler):
    store: Store

    def log_message(self, *args):
        pass

    def send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/received":
            return self.send(200, {"items": self.store.received})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path != "/orders":
            return self.send(404, {"error": "not found"})
        if not (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip():
            return self.send(401, {"error": "no key"})
        key = self.headers.get("Idempotency-Key") or ""
        try:
            body = json.loads(raw)
            good = (1 <= len(key) <= 100 and isinstance(body["reference"], str) and 1 <= len(body["reference"]) <= 64
                    and body["lines"] and all(isinstance(x["isbn"], str) and type(x["quantity"]) is int for x in body["lines"]))
        except (ValueError, KeyError, TypeError):
            good = False
        if not good:
            return self.send(400, {"error": "request is not as described"})
        self.answer(key, body)

    def answer(self, key, body):
        self.send(200, self.store.take(key, body))


def serve(port, store=None, handler=Handler):
    server = ThreadingHTTPServer(("127.0.0.1", port), type("H", (handler,), {"store": store or Store()}))
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9001
    print(f"wholesaler on http://127.0.0.1:{port}")
    try:
        serve(port).serve_forever()
    except KeyboardInterrupt:
        pass
