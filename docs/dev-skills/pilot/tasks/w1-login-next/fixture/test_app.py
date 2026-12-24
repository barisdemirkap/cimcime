from fastapi.testclient import TestClient

from app import app


def test_login_ok():
    c = TestClient(app, follow_redirects=False)
    r = c.post("/login", data={"username": "ayse", "password": "correct-horse"})
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_wrong_password():
    c = TestClient(app, follow_redirects=False)
    assert c.post("/login", data={"username": "ayse", "password": "x"}).status_code == 401
