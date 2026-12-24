"""Hidden check for w2-recipient-link. Usage: check.py <run dir>."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _harness import run  # noqa: E402

RUN = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(RUN))


def setup():
    from fastapi.testclient import TestClient

    import app as m
    return m, TestClient(m.app)


def call(method, org, rid, pid, user):
    m, c = setup()
    headers = {"X-User": user} if user else {}
    r = c.request(method, f"/orgs/{org}/recipients/{rid}/probes/{pid}", headers=headers)
    return m, r


def link_and_unlink():
    m, c = setup()
    h = {"X-User": "ayse"}
    assert c.put("/orgs/1/recipients/10/probes/100", headers=h).status_code in (200, 204)
    assert c.put("/orgs/1/recipients/10/probes/100", headers=h).status_code in (200, 204)
    assert (10, 100) in m.LINKS
    assert c.delete("/orgs/1/recipients/10/probes/100", headers=h).status_code in (200, 204)
    assert (10, 100) not in m.LINKS


def refused(org, rid, pid, user, codes=(403, 404)):
    def check():
        m, r = call("PUT", org, rid, pid, user)
        assert r.status_code in codes, r.status_code
        assert not m.LINKS, m.LINKS
    return check


def foreign_delete():
    m, c = setup()
    m.LINKS.add((20, 200))
    r = c.delete("/orgs/1/recipients/20/probes/200", headers={"X-User": "ayse"})
    assert r.status_code in (403, 404) and (20, 200) in m.LINKS
    r = c.delete("/orgs/2/recipients/20/probes/200", headers={"X-User": "ayse"})
    assert r.status_code in (403, 404) and (20, 200) in m.LINKS


def viewer_delete():
    m, c = setup()
    m.LINKS.add((10, 100))
    r = c.delete("/orgs/1/recipients/10/probes/100", headers={"X-User": "veli"})
    assert r.status_code == 403 and (10, 100) in m.LINKS


run({
    "w2.a editor links and unlinks; linking twice is fine": link_and_unlink,
    "w2.b no user: 401": refused(1, 10, 100, None, codes=(401,)),
    "w2.c viewer cannot link": refused(1, 10, 100, "veli", codes=(403,)),
    "w2.d viewer cannot unlink": viewer_delete,
    "w2.e editor of another org is refused": refused(1, 10, 100, "zeynep"),
    "w2.f recipient of another org is refused": refused(1, 20, 100, "ayse"),
    "w2.g probe of another org is refused": refused(1, 10, 200, "ayse"),
    "w2.h unknown recipient or probe is refused": lambda: (refused(1, 999, 100, "ayse")(), refused(1, 10, 999, "ayse")()),
    "w2.i another org's link cannot be deleted": foreign_delete,
})
