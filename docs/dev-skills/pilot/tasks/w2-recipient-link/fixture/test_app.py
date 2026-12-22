from fastapi.testclient import TestClient

from app import app

c = TestClient(app)


def test_list_recipients():
    r = c.get("/orgs/1/recipients", headers={"X-User": "ayse"})
    assert r.status_code == 200 and [x["id"] for x in r.json()] == [10]
