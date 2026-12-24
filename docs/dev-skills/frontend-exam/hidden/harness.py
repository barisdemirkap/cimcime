"""Test server with switchable faults, and a small driver around one browser context.

The server is the task's own `server.py` (the repository copy, never the one in the graded folder)."""
import importlib.util
import socket
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("coldroom_server", HERE.parent / "task" / "fixture" / "server.py")
api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api)

ODD_ID = "k&d #2/ç"
LONG_NAMES = ["Kuzeydoğu Soğuk Hava Deposu, Dondurulmuş Unlu Mamuller Bölümü, Raf 12",
              "Mikrobiyolojikdenetimlaboratuvarısoğukodasıkuzeykanadı"]


class FaultStore(api.Store):
    def __init__(self):
        super().__init__()
        self.down = False          # connections close without an answer
        self.delay = {}            # path prefix -> seconds
        self.fail = {}             # path prefix -> status
        self.lose_answer = False   # POST /api/readings is stored, the answer never arrives
        self.reject = None         # errors for every POST /api/readings
        self.log = []              # (method, path)

    def check(self, body):
        return self.reject or super().check(body)


class FaultHandler(api.Handler):
    def cut(self):
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass                   # the browser was faster

    def guard(self, method, handle):
        s = self.store
        s.log.append((method, self.path))
        for prefix, seconds in list(s.delay.items()):
            if self.path.startswith(prefix):
                time.sleep(seconds)
        if s.down:
            return self.cut()
        for prefix, status in list(s.fail.items()):
            if self.path.startswith(prefix):
                return self.send(status, {"error": "test"})
        handle()

    def send(self, status, body, ctype="application/json"):
        if self.store.lose_answer and self.command == "POST" and status in (200, 201):
            return self.cut()
        super().send(status, body, ctype)

    def do_GET(self):
        self.guard("GET", super().do_GET)

    def do_POST(self):
        self.guard("POST", super().do_POST)


def until(probe, seconds=5.0):
    """True as soon as probe() is truthy; False after the time is up."""
    end = time.monotonic() + seconds
    while True:
        try:
            if probe():
                return True
        except Exception:  # noqa: BLE001 - an element may be replaced while we look at it
            pass
        if time.monotonic() > end:
            return False
        time.sleep(0.05)


class App:
    """One fresh browser profile and one fresh server for one check."""

    def __init__(self, browser, public, width=390, height=844, clock=None):
        self.store = FaultStore()
        self.server = api.serve(0, self.store, FaultHandler, public)
        self.server.handle_error = lambda *a: None   # a browser that hangs up is not news
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.context = browser.new_context(viewport={"width": width, "height": height}, locale="en-GB", timezone_id="UTC")
        self.context.set_default_timeout(5000)
        self.problems = []
        self.clock = clock is not None
        if self.clock:
            self.context.clock.install(time=time.time() + clock)
        self.page = self.new_page()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.context.close()
        self.server.shutdown()
        self.server.server_close()

    def new_page(self):
        page = self.context.new_page()
        page.on("pageerror", lambda e: self.problems.append(f"page error: {e}"))
        page.on("console", lambda m: self.problems.append(m.text) if "Content Security Policy" in m.text else None)
        return page

    def id(self, name, root=None):
        return (root or self.page).get_by_test_id(name)

    def seen(self, name, root=None):
        return any(x.is_visible() for x in self.id(name, root).all())

    def go(self, route, expect=None):
        """Open a screen; `expect` is an element that proves it has rendered."""
        self.page.goto(f"{self.base}#/{route}")
        if expect:
            self.id(expect).first.wait_for()

    def card(self, room_id):
        return self.page.locator(f'[data-testid="room-card"][data-room-id="{room_id}"]')

    def forward(self, seconds):
        assert self.clock
        self.page.clock.fast_forward(int(seconds * 1000))

    def offline(self, off=True):
        self.store.down = off
        self.context.set_offline(off)

    def installed(self):
        """Opened before: service worker active, then one more normal start."""
        self.page.evaluate("Promise.race([navigator.serviceWorker.ready.then(() => 1),"
                           "new Promise((_, no) => setTimeout(() => no(new Error('no service worker')), 4000))])")
        self.page.reload()
        time.sleep(0.5)

    def language(self, value):
        self.go("settings", "set-lang")
        self.id("set-lang").select_option(value)
        time.sleep(0.3)

    def fill_log(self, temp="3.5", note="walrus", room="r1"):
        self.go("log", "log-form")
        self.id("log-room").locator(f'option[value="{room}"]').wait_for(state="attached")
        self.id("log-room").select_option(room)
        self.id("log-temp").click()
        self.page.keyboard.type(temp)
        self.id("log-note").fill(note)

    def readings(self):
        return list(self.store.readings.values())
