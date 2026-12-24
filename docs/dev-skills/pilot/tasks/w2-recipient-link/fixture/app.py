"""Farm cloud API (fixture). Several farms (orgs) share one server; data lives in memory."""
from dataclasses import dataclass

from fastapi import Depends, FastAPI, Header, HTTPException

app = FastAPI()


@dataclass
class User:
    name: str
    org_id: int
    role: str  # "viewer" | "editor"


USERS = {
    "ayse": User("ayse", 1, "editor"),
    "veli": User("veli", 1, "viewer"),
    "zeynep": User("zeynep", 2, "editor"),
}
# id -> row
RECIPIENTS = {10: {"id": 10, "org_id": 1, "name": "Night guard"}, 20: {"id": 20, "org_id": 2, "name": "Owner"}}
PROBES = {100: {"id": 100, "org_id": 1, "name": "Pond 1 oxygen"}, 200: {"id": 200, "org_id": 2, "name": "Tank A"}}
# (recipient_id, probe_id): alarms for the probe are sent to the recipient
LINKS: set[tuple[int, int]] = set()


def current_user(x_user: str | None = Header(default=None)) -> User:
    user = USERS.get(x_user or "")
    if user is None:
        raise HTTPException(401, "sign in")
    return user


@app.get("/orgs/{org_id}/recipients")
def list_recipients(org_id: int, user: User = Depends(current_user)):
    if user.org_id != org_id:
        raise HTTPException(404, "not found")
    return [r for r in RECIPIENTS.values() if r["org_id"] == org_id]


@app.get("/orgs/{org_id}/probes")
def list_probes(org_id: int, user: User = Depends(current_user)):
    if user.org_id != org_id:
        raise HTTPException(404, "not found")
    return [p for p in PROBES.values() if p["org_id"] == org_id]
