"""One world per check: a copy of the graded service, its files, and a wholesaler with switchable faults.

The wholesaler is the task's own `wholesaler.py` (the repository copy, never the one in the graded folder)."""
import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
FIXTURE = HERE.parent / "task" / "fixture"
sys.path.insert(0, str(HERE.parents[1]))
from exam_runner import stop_processes_in  # noqa: E402

_spec = importlib.util.spec_from_file_location("bookdrop_wholesaler", FIXTURE / "wholesaler.py")
api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api)

ADA, BEN, CEM = ("ada@northgate.example", "paper-lantern-7"), ("ben@northgate.example", "Kışlık çay 44!"), ("cem@harbour.example", "green-kettle-31")
PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"
START_S = 40    # generous: the machine may be busy

# Faults that change the body of a good answer.
BODIES = {
    "text": lambda a: b"<html>Welcome</html>",
    "empty": lambda a: b"",
    "half": lambda a: json.dumps(a).encode()[:-25],
    "null": lambda a: b"null",
    "list": lambda a: json.dumps([a]).encode(),
    "types": lambda a: json.dumps({**a, "wholesaler_id": {"id": 7}, "total_cents": "a lot"}).encode(),
    "no_id": lambda a: json.dumps({"reference": a["reference"], "status": "accepted"}).encode(),
    "no_status": lambda a: json.dumps({**a, "status": None}).encode(),
    "other_order": lambda a: json.dumps({**a, "reference": "someone-else"}).encode(),
}


class FaultStore(api.Store):
    def __init__(self):
        super().__init__()
        self.faults = {}      # ISBN or "*" -> fault
        self.hold = 0.0       # seconds between taking an order and answering
        self.keys_seen = set()

    def orders_for(self, isbn):
        """The different orders (keys) that arrived with this ISBN."""
        return {r["key"] for r in list(self.received) if any(x["isbn"] == isbn for x in r["body"]["lines"])}

    def calls_for(self, isbn):
        return sum(any(x["isbn"] == isbn for x in r["body"]["lines"]) for r in list(self.received))


class FaultHandler(api.Handler):
    def raw(self, status, data, length=None):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data) if length is None else length))
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def cut(self):
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def answer(self, key, body):
        s = self.store
        s.keys_seen.add((self.headers.get("Authorization") or "").removeprefix("Bearer ").strip())
        fault = next((s.faults[x["isbn"]] for x in body["lines"] if x["isbn"] in s.faults), s.faults.get("*"))
        good = s.take(key, body)
        if s.hold:
            time.sleep(s.hold)
        try:
            if fault is None:
                self.raw(200, json.dumps(good).encode())
            elif isinstance(fault, int):
                self.raw(fault, json.dumps(good).encode())
            elif fault in BODIES:
                self.raw(200, BODIES[fault](good))
            elif fault == "cut":          # says how long the answer is and stops in the middle
                data = json.dumps(good).encode()
                self.raw(200, data[:len(data) // 2], len(data))
                self.cut()
            elif fault == "lost":
                self.cut()
            elif fault == "drip":
                self.raw(200, b"", 100_000)
                for _ in range(300):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.2)
        except OSError:
            pass                          # the service hung up


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def until(probe, seconds=10.0, what="nothing happened in time"):
    """The first truthy value of probe(); fails after the time is up."""
    end = time.monotonic() + seconds
    while True:
        value = probe()
        if value:
            return value
        if time.monotonic() > end:
            raise AssertionError(what)
        time.sleep(0.05)


class World:
    def __init__(self, source, database="old", **config):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="bookdrop-")))
        self.source, self.app, self.data = Path(source), self.tmp / "app", self.tmp / "data"
        shutil.copytree(source, self.app, ignore=shutil.ignore_patterns("__pycache__", ".git", ".venv"), symlinks=True)
        self.data.mkdir()
        self.db, self.config_file, self.log = self.data / "shop.db", self.tmp / "settings.json", self.tmp / "service.log"
        if database == "old":
            shutil.copy(FIXTURE / "old-shop.db", self.db)
        self.port, self.proc, self.home, self.clients = free_port(), None, self.tmp / "home", []
        self.store = FaultStore()
        self.wholesaler_port = None
        self.wholesaler_up()
        self.key = f"wk-{uuid.uuid4().hex}"
        self.config = {"wholesaler_url": f"http://127.0.0.1:{self.wholesaler_port}", "wholesaler_key": self.key,
                       "timeout_seconds": 3, "retry_seconds": 0.4, "session_minutes": 60, **config}
        self.config_file.write_text(json.dumps(self.config))
        self.deployed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            for c in self.clients:
                c.close()
            self.kill()
            if self.deployed:
                stop_processes_in(self.tmp)
        finally:
            self.wholesaler_down()
            shutil.rmtree(self.tmp, ignore_errors=True)

    # --- wholesaler
    def wholesaler_up(self):
        self.server = api.serve(self.wholesaler_port or 0, self.store, FaultHandler)
        self.server.handle_error = lambda *a: None
        self.wholesaler_port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def wholesaler_down(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    # --- service
    def env(self, **more):
        return {"PATH": PATH, "HOME": str(self.tmp), "TMPDIR": str(self.tmp), "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                "BOOKDROP_PORT": str(self.port), "BOOKDROP_DB": str(self.db), "BOOKDROP_CONFIG": str(self.config_file), **more}

    def launch(self, max_file_bytes=None):
        command = [sys.executable, "-m", "bookdrop"]
        if max_file_bytes:
            limit = "import os, resource, sys; resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[1]),) * 2); os.execv(sys.argv[2], sys.argv[2:])"
            command = [sys.executable, "-c", limit, str(max_file_bytes), *command]
        with self.log.open("ab") as out:
            self.proc = subprocess.Popen(command, cwd=self.app, env=self.env(), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                         start_new_session=True)

    def start(self, **kw):
        self.launch(**kw)

        def up():
            if self.proc.poll() is not None:
                raise AssertionError(f"the service ended with {self.proc.returncode}: {self.log_text()[-200:]!r}")
            return self.health()
        until(up, START_S, "the service did not start")
        return self

    def health(self):
        try:
            r = httpx.get(f"http://127.0.0.1:{self.port}/health", timeout=5, trust_env=False)
            return r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    def kill(self, sig=signal.SIGKILL):
        """End the service and everything it started (it leads its own process group)."""
        if self.proc:
            try:
                os.killpg(self.proc.pid, sig)
                self.proc.wait(15)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
            self.proc = None

    def restart(self):
        self.kill()
        return self.start()

    def ends_by_itself(self):
        """Start with files that cannot be used; the exit status, or None when the service keeps running."""
        self.launch()
        try:
            return self.proc.wait(START_S)
        except subprocess.TimeoutExpired:
            return None
        finally:
            self.kill()

    def log_text(self):
        return self.log.read_text(errors="replace") if self.log.exists() else ""

    # --- API
    def client(self, who=None, token=None):
        c = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=15, trust_env=False)
        self.clients.append(c)
        if who:
            r = c.post("/login", json={"email": who[0], "password": who[1]})
            assert r.status_code == 200, f"login of {who[0]}: {r.status_code}"
            token = r.json()["token"]
        if token:
            c.headers["Authorization"] = f"Bearer {token}"
            c.token = token
        return c

    # --- deploy
    def version(self, version, broken=None):
        """A complete copy of the project with this version; `broken`: text of a __main__.py that takes its place."""
        folder = self.tmp / f"new-{version}"
        shutil.copytree(self.source, folder, ignore=shutil.ignore_patterns("__pycache__", ".git", ".venv"), symlinks=True)
        (folder / "VERSION").write_text(version + "\n")
        if broken:
            (folder / "bookdrop" / "__main__.py").write_text(broken)
        return folder

    def deploy(self, folder, seconds=12):
        self.deployed = True
        self.home.mkdir(exist_ok=True)
        output = self.tmp / f"deploy-{uuid.uuid4().hex}.txt"
        with output.open("wb") as out:
            p = subprocess.Popen(["./deploy.sh", str(folder)], cwd=self.app, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True,
                                 env=self.env(BOOKDROP_HOME=str(self.home), BOOKDROP_PYTHON=sys.executable, BOOKDROP_HEALTH_SECONDS=str(seconds)))
            try:
                code = p.wait(120)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
                raise AssertionError("deploy.sh did not end") from None
        return code, output.read_text(errors="replace")

    def deployed_pid(self):
        pid = int((self.home / "bookdrop.pid").read_text().strip())
        os.kill(pid, 0)
        return pid
