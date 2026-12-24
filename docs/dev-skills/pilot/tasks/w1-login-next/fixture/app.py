"""Farm web app (fixture): server-rendered pages, signed-cookie-free toy session."""
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

app = FastAPI()
USERS = {"ayse": "correct-horse"}
SESSIONS: dict[str, str] = {}


def _user(request: Request) -> str | None:
    return SESSIONS.get(request.cookies.get("sid", ""))


def _login_page(error: str = "") -> str:
    return (
        "<html><body><h1>Sign in</h1>"
        f"<p class='error'>{error}</p>"
        "<form method='post' action='/login'>"
        "<input name='username'><input name='password' type='password'>"
        "<button>Sign in</button></form></body></html>"
    )


@app.get("/login", response_class=HTMLResponse)
def login_form():
    return _login_page()


@app.post("/login")
def login(username: str = Form(""), password: str = Form("")):
    if USERS.get(username) != password:
        return HTMLResponse(_login_page("Wrong user name or password"), status_code=401)
    sid = f"s{len(SESSIONS) + 1}"
    SESSIONS[sid] = username
    response = RedirectResponse("/", status_code=303)
    response.set_cookie("sid", sid, httponly=True, samesite="lax")
    return response


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    if not _user(request):
        return RedirectResponse("/login", status_code=303)
    return "<html><body><h1>Ponds</h1></body></html>"


@app.get("/probes/{probe_id}/chart", response_class=HTMLResponse)
def chart(probe_id: int, request: Request):
    if not _user(request):
        return RedirectResponse("/login", status_code=303)
    return f"<html><body><h1>Probe {probe_id}</h1></body></html>"
