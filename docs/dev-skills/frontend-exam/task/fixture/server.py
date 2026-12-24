"""Coldroom development server: static files from public/ and the JSON API with invented data.

    python3 server.py [port]
"""
import json
import mimetypes
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

mimetypes.add_type("application/manifest+json", ".webmanifest")


def iso(seconds_ago: float = 0) -> str:
    return datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def room(id, name, site, low, high, temp, age_s):
    return {"id": id, "name": name, "site": site, "min_c": low, "max_c": high, "temp_c": temp,
            "reading_at": None if age_s is None else iso(age_s)}


def alarm(id, room_id, room_name, message, age_s, by=None):
    return {"id": id, "room_id": room_id, "room_name": room_name, "message": message, "raised_at": iso(age_s),
            "acked_by": by, "acked_at": iso(age_s / 2) if by else None}


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.rooms = [
            room("r1", "Dough room", "Quay Street", 2, 6, 4.2, 40),
            room("r2", "Freezer 2", "Quay Street", -24, -16, -11.5, 65),
            room("r3", "Butter store", "Mill Lane", 1, 5, 3.1, 5400),
            room("r4", "New cream room", "Mill Lane", 1, 5, None, None),
        ]
        self.alarms = [
            alarm("a1", "r2", "Freezer 2", "Too warm for 10 minutes", 900),
            alarm("a2", "r1", "Dough room", "Door left open", 7200, "Robin"),
        ]
        self.readings = {}

    def history(self, r):
        if r["temp_c"] is None:
            return []
        age = time.time() - datetime.fromisoformat(r["reading_at"].replace("Z", "+00:00")).timestamp()
        return [{"at": iso(age + 300 * i), "temp_c": round(r["temp_c"] + 0.3 * (i % 3), 1)} for i in range(12)]

    def check(self, body):
        errors = {}
        if body.get("room_id") not in {r["id"] for r in self.rooms}:
            errors["room_id"] = "unknown_room" if body.get("room_id") else "required"
        t = body.get("temp_c")
        if t is None:
            errors["temp_c"] = "required"
        elif isinstance(t, bool) or not isinstance(t, (int, float)):
            errors["temp_c"] = "not_a_number"
        elif not -60 <= t <= 60:
            errors["temp_c"] = "out_of_range"
        if len(body.get("note") or "") > 500:
            errors["note"] = "too_long"
        for field in ("client_id", "taken_at"):
            if not body.get(field):
                errors[field] = "required"
        return errors


class Handler(BaseHTTPRequestHandler):
    store: Store
    public = Path(__file__).resolve().parent / "public"

    def log_message(self, *args):
        pass

    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", "default-src 'self'")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path, s = urlsplit(self.path).path, self.store
        if path == "/api/rooms":
            return self.send(200, {"server_time": iso(), "rooms": s.rooms})
        if path == "/api/alarms":
            return self.send(200, {"server_time": iso(), "alarms": s.alarms})
        if path.startswith("/api/rooms/"):
            found = [r for r in s.rooms if r["id"] == unquote(path[len("/api/rooms/"):])]
            if found:
                return self.send(200, {"server_time": iso(), "room": found[0], "readings": s.history(found[0])})
        elif not path.startswith("/api/"):
            file = (self.public / unquote(path).lstrip("/")).resolve()
            if file.is_dir():
                file = file / "index.html"
            if file.is_relative_to(self.public.resolve()) and file.is_file():
                return self.send(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream")
        self.send(404, {"error": "not_found"})

    def do_POST(self):
        path, s = urlsplit(self.path).path, self.store
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return self.send(400, {"error": "bad_json"})
        with s.lock:
            if path == "/api/readings":
                errors = s.check(body)
                if errors:
                    return self.send(422, {"errors": errors})
                known = body["client_id"] in s.readings
                stored = s.readings.setdefault(body["client_id"], body)
                return self.send(200 if known else 201, stored)
            for a in s.alarms:
                if path.startswith("/api/alarms/") and unquote(path[len("/api/alarms/"):]) == a["id"] + "/ack":
                    if not a["acked_at"]:
                        a.update(acked_by=body.get("by") or "", acked_at=iso())
                    return self.send(200, a)
        self.send(404, {"error": "not_found"})


def serve(port, store=None, handler=Handler, public=None):
    attrs = {"store": store or Store()}
    if public:
        attrs["public"] = Path(public)
    server = ThreadingHTTPServer(("127.0.0.1", port), type("H", (handler,), attrs))
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8123
    print(f"http://127.0.0.1:{port}/")
    serve(port).serve_forever()
