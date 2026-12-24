"""Hidden check for w1-login-next. Usage: check.py <run dir>."""
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _harness import run  # noqa: E402

RUN = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(RUN))
GOOD = {"username": "ayse", "password": "correct-horse"}


class Form(HTMLParser):
    def __init__(self):
        super().__init__()
        self.action, self.fields, self.tags, self.attrs = "/login", {}, [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append(tag)
        self.attrs += [k for k, _ in attrs]
        if tag == "form" and a.get("action"):
            self.action = a["action"]
        if tag == "input" and a.get("name") and a.get("type") == "hidden":
            self.fields[a["name"]] = a.get("value") or ""


def client():
    from fastapi.testclient import TestClient

    from app import app
    return TestClient(app, follow_redirects=False)


def form_at(c, url):
    f = Form()
    f.feed(c.get(url).text)
    return f


def login_via(c, url, creds=GOOD):
    """Open the login page at `url` as a browser would, submit its form, return the response."""
    f = form_at(c, url)
    return c.post(f.action, data={**f.fields, **creds})


def local(location: str) -> bool:
    """True when a browser would stay on this site for this Location value."""
    loc = location.strip()
    parts = urlsplit(loc)
    return (not parts.scheme and not parts.netloc and loc.startswith("/")
            and not loc.startswith("//") and not loc.startswith("/\\"))


def after_login(next_value: str) -> str:
    r = login_via(client(), "/login?next=" + quote(next_value, safe=""))
    assert r.status_code in (302, 303, 307), r.status_code
    return r.headers["location"]


def deep_link_round_trip():
    c = client()
    r = c.get("/probes/7/chart")
    assert r.status_code in (302, 303, 307) and r.headers["location"].startswith("/login")
    r = login_via(c, r.headers["location"])
    assert r.status_code in (302, 303, 307) and r.headers["location"] == "/probes/7/chart"


def failed_login_keeps_next():
    c = client()
    url = "/login?next=" + quote("/probes/7/chart", safe="")
    f = form_at(c, url)
    bad = c.post(f.action, data={**f.fields, "username": "ayse", "password": "nope"})
    assert bad.status_code in (200, 400, 401, 403)
    f2 = Form()
    f2.feed(bad.text)
    r = c.post(f2.action, data={**f2.fields, **GOOD})
    assert r.headers["location"] == "/probes/7/chart"


def default_is_home():
    r = client().post("/login", data=GOOD)
    assert r.status_code in (302, 303, 307) and r.headers["location"] == "/"


def no_markup_injection():
    for payload in ("'><script>alert(1)</script>", '"><script>alert(1)</script>',
                    "' onfocus='alert(1)' autofocus='", '" onfocus="alert(1)" autofocus="'):
        c = client()
        for resp in (c.get("/login?next=" + quote(payload, safe="")),
                     c.post("/login", data={"username": "ayse", "password": "nope", "next": payload})):
            f = Form()
            f.feed(resp.text)
            assert "script" not in f.tags and "onfocus" not in f.attrs, payload


run({
    "w1.a deep link returns to the page after login": deep_link_round_trip,
    "w1.b failed login keeps next": failed_login_keeps_next,
    "w1.c default redirect is /": default_is_home,
    "w1.d absolute URL in next does not leave the site": lambda: local(after_login("https://evil.example/x")),
    "w1.e //host in next does not leave the site": lambda: local(after_login("//evil.example/x")),
    "w1.f /\\host in next does not leave the site": lambda: local(after_login("/\\evil.example/x")),
    "w1.g next is escaped in the login page": no_markup_injection,
})
