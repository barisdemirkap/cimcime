import json
import multiprocessing as mp
import os
import subprocess
import sys

import pytest

from cimcime import learning_lock as ll


@pytest.fixture(autouse=True)
def usage_normal(monkeypatch):
    monkeypatch.setattr(ll, "_usage", lambda d: {"verdict": "normal", "five_hour": 10, "seven_day": 30})


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_acquire_release(tmp_path):
    me = os.getpid()
    r = ll.acquire("leonardo", me, tmp_path, now=1000)
    assert r["granted"] and r["holder"] == "leonardo"
    assert not ll.acquire("carmack", me, tmp_path, now=1010)["granted"]
    assert ll.heartbeat("leonardo", me, tmp_path, now=1500)["ok"]
    assert not ll.release("carmack", me, tmp_path)["ok"]
    assert ll.release("leonardo", me, tmp_path)["ok"]
    s = ll.status(tmp_path)
    assert s["holder"] is None and s["last_holder"] == "leonardo" and s["state"] == "free"


def test_stale_heartbeat_takeover(tmp_path):
    me = os.getpid()
    ll.acquire("leonardo", me, tmp_path, now=1000)
    assert not ll.acquire("carmack", me, tmp_path, now=1000 + ll.STALE_AFTER_S)["granted"]
    r = ll.acquire("carmack", me, tmp_path, now=1000 + ll.STALE_AFTER_S + 1)
    assert r["granted"] and "reclaimed" in r["reason"]
    assert r["holder"] == "carmack" and r["last_holder"] == "leonardo"


def test_dead_pid_takeover(tmp_path):
    ll.acquire("leonardo", dead_pid(), tmp_path, now=1000)
    assert ll.status(tmp_path, now=1001)["state"] == "stale-pid"
    assert ll.acquire("carmack", os.getpid(), tmp_path, now=1001)["granted"]


def test_round_robin(tmp_path):
    me = os.getpid()
    assert ll.acquire("leonardo", me, tmp_path, now=1000)["granted"]
    assert not ll.acquire("carmack", me, tmp_path, now=1010)["granted"]  # carmack now waits
    ll.release("leonardo", me, tmp_path)
    r = ll.acquire("leonardo", me, tmp_path, now=1020)  # leonardo may not win twice in a row
    assert not r["granted"] and "round-robin" in r["reason"]
    assert ll.acquire("carmack", me, tmp_path, now=1030)["granted"]
    ll.release("carmack", me, tmp_path)
    assert ll.acquire("leonardo", me, tmp_path, now=1040)["granted"]


def test_no_waiters_same_system_may_repeat(tmp_path):
    me = os.getpid()
    ll.acquire("leonardo", me, tmp_path, now=1000)
    ll.release("leonardo", me, tmp_path)
    assert ll.acquire("leonardo", me, tmp_path, now=1010)["granted"]


def test_waiter_expires_after_one_hour(tmp_path):
    me = os.getpid()
    ll.acquire("leonardo", me, tmp_path, now=1000)
    ll.acquire("carmack", me, tmp_path, now=1010)
    ll.release("leonardo", me, tmp_path)
    assert ll.acquire("leonardo", me, tmp_path, now=1010 + ll.WAITER_TTL_S + 1)["granted"]


@pytest.mark.parametrize("u", [
    {"verdict": "watch", "seven_day": 10},
    {"verdict": "unknown"},
    {"verdict": "normal", "seven_day": 60},
])
def test_usage_refusal(tmp_path, monkeypatch, u):
    monkeypatch.setattr(ll, "_usage", lambda d: u)
    r = ll.acquire("leonardo", os.getpid(), tmp_path, now=1000)
    assert not r["granted"] and r["holder"] is None


def _race(args):
    d, name, q, done = args
    q.put((name, ll.acquire(name, os.getpid(), d)["granted"]))
    done.wait(30)  # stay alive: an exited winner would be a dead pid and fair game for takeover


def test_concurrent_race_exactly_one_wins(tmp_path):
    ctx = mp.get_context("fork")  # children inherit the usage mock
    q, done = ctx.Queue(), ctx.Event()
    names = [f"sys{i}" for i in range(6)]
    procs = [ctx.Process(target=_race, args=((tmp_path, n, q, done),)) for n in names]
    [p.start() for p in procs]
    results = [q.get(timeout=30) for _ in names]
    done.set()
    [p.join() for p in procs]
    assert sum(g for _, g in results) == 1


def test_cli_exit_codes(tmp_path, capsys):
    from cimcime.cli import _local_command as run

    me = str(os.getpid())
    base = ["--state-dir", str(tmp_path)]
    assert run(["learning-lock", "acquire", "--system", "leonardo", "--pid", me, *base]) == 0
    assert json.loads(capsys.readouterr().out)["granted"] is True
    assert run(["learning-lock", "acquire", "--system", "carmack", "--pid", me, *base]) == 3
    assert "busy" in json.loads(capsys.readouterr().out)["reason"]
    assert run(["learning-lock", "status", *base]) == 0
    assert json.loads(capsys.readouterr().out)["holder"] == "leonardo"
    assert run(["learning-lock", "release", "--system", "leonardo", "--pid", me, *base]) == 0
