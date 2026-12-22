import json
import multiprocessing as mp
import os
import subprocess
import sys

import pytest

from cimcime import learning_lock as ll
from cimcime import usage_guard


def set_usage(monkeypatch, seven_day, verdict="normal"):
    monkeypatch.setattr(ll, "_usage", lambda d: {"verdict": verdict, "five_hour": 10, "seven_day": seven_day})


@pytest.fixture(autouse=True)
def usage_normal(monkeypatch):
    set_usage(monkeypatch, 30)


@pytest.fixture
def mid(monkeypatch):
    set_usage(monkeypatch, 70)


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_acquire_release(tmp_path, mid):
    me = os.getpid()
    r = ll.acquire("leonardo", me, tmp_path, now=1000)
    assert r["granted"] and r["holder"] == "leonardo"
    r = ll.acquire("carmack", me, tmp_path, now=1010)
    assert not r["granted"] and "tier-single" in r["reason"] and "carmack" in r["waiters"]
    assert ll.heartbeat("leonardo", me, tmp_path, now=1500)["ok"]
    assert not ll.release("carmack", me, tmp_path)["ok"]
    assert ll.release("leonardo", me, tmp_path)["ok"]
    s = ll.status(tmp_path)
    assert s["holder"] is None and s["holders"] == {} and s["last_holder"] == "leonardo" and s["state"] == "free"


def test_stale_heartbeat_takeover(tmp_path, mid):
    me = os.getpid()
    ll.acquire("leonardo", me, tmp_path, now=1000)
    assert not ll.acquire("carmack", me, tmp_path, now=1000 + ll.STALE_AFTER_S)["granted"]
    r = ll.acquire("carmack", me, tmp_path, now=1000 + ll.STALE_AFTER_S + 1)
    assert r["granted"] and "reclaimed" in r["reason"]
    assert r["holder"] == "carmack" and r["last_holder"] == "leonardo" and list(r["holders"]) == ["carmack"]


def test_dead_pid_takeover(tmp_path):
    ll.acquire("leonardo", dead_pid(), tmp_path, now=1000)
    assert ll.status(tmp_path, now=1001)["state"] == "stale-pid"
    assert ll.acquire("carmack", os.getpid(), tmp_path, now=1001)["granted"]


def test_round_robin(tmp_path, mid):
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


def test_waiter_expires_after_one_hour(tmp_path, mid):
    me = os.getpid()
    ll.acquire("leonardo", me, tmp_path, now=1000)
    ll.acquire("carmack", me, tmp_path, now=1010)
    ll.release("leonardo", me, tmp_path)
    assert ll.acquire("leonardo", me, tmp_path, now=1010 + ll.WAITER_TTL_S + 1)["granted"]


def test_two_concurrent_holders_at_low_usage(tmp_path):
    me = os.getpid()
    assert ll.acquire("leonardo", me, tmp_path, now=1000)["granted"]
    r = ll.acquire("carmack", me, tmp_path, now=1010)
    assert r["granted"] and r["tier"] == "low" and set(r["holders"]) == {"leonardo", "carmack"}
    r = ll.acquire("columbus", me, tmp_path, now=1020)
    assert not r["granted"] and "busy" in r["reason"] and "columbus" in r["waiters"]
    assert ll.heartbeat("carmack", me, tmp_path, now=1100)["ok"]
    assert ll.release("leonardo", me, tmp_path)["ok"]
    s = ll.status(tmp_path, now=1101)
    assert list(s["holders"]) == ["carmack"] and s["last_holder"] == "leonardo"
    assert ll.acquire("columbus", me, tmp_path, now=1110)["granted"]


def test_mid_tier_refuses_second_but_keeps_existing_holders(tmp_path, monkeypatch):
    me = os.getpid()
    assert ll.acquire("leonardo", me, tmp_path, now=1000)["granted"]
    assert ll.acquire("carmack", me, tmp_path, now=1010)["granted"]  # low tier: two holders
    set_usage(monkeypatch, 70)
    r = ll.acquire("columbus", me, tmp_path, now=1020)
    assert not r["granted"] and "tier-single" in r["reason"]
    assert set(r["holders"]) == {"leonardo", "carmack"}  # nobody is killed
    assert ll.heartbeat("carmack", me, tmp_path, now=1030)["ok"]
    ll.release("leonardo", me, tmp_path)
    assert not ll.acquire("columbus", me, tmp_path, now=1040)["granted"]  # carmack still holds
    ll.release("carmack", me, tmp_path)
    assert ll.acquire("columbus", me, tmp_path, now=1050)["granted"]


def test_stale_takeover_per_holder(tmp_path):
    me = os.getpid()
    ll.acquire("leonardo", me, tmp_path, now=1000)
    ll.acquire("carmack", dead_pid(), tmp_path, now=1000)
    s = ll.status(tmp_path, now=1001)
    assert s["holders"]["leonardo"]["state"] == "held" and s["holders"]["carmack"]["state"] == "stale-pid"
    r = ll.acquire("columbus", me, tmp_path, now=1001)
    assert r["granted"] and "reclaimed" in r["reason"] and set(r["holders"]) == {"leonardo", "columbus"}
    assert r["last_holder"] == "carmack"
    # leonardo's heartbeat goes stale on its own; columbus (fresh) stays
    ll.heartbeat("columbus", me, tmp_path, now=1000 + ll.STALE_AFTER_S)
    r = ll.acquire("carmack", me, tmp_path, now=1001 + ll.STALE_AFTER_S)
    assert r["granted"] and set(r["holders"]) == {"columbus", "carmack"}


def test_migrates_old_single_holder_format(tmp_path):
    me = os.getpid()
    (tmp_path / ll.LOCK_FILE).write_text(json.dumps({"holder": "leonardo", "pid": me, "acquired_at": 1000,
                                                     "heartbeat_at": 1000, "last_holder": "carmack", "waiters": {"carmack": 1005}}))
    s = ll.status(tmp_path, now=1010)
    assert list(s["holders"]) == ["leonardo"] and s["holders"]["leonardo"]["pid"] == me
    assert s["last_holder"] == "carmack" and "carmack" in s["waiters"] and s["holder"] == "leonardo"
    assert ll.heartbeat("leonardo", me, tmp_path, now=1020)["ok"]
    assert "holders" in json.loads((tmp_path / ll.LOCK_FILE).read_text())
    (tmp_path / ll.LOCK_FILE).write_text(json.dumps({"holder": None, "pid": None, "last_holder": "x", "waiters": {}}))
    assert ll.status(tmp_path)["holders"] == {}


@pytest.mark.parametrize("u", [
    {"verdict": "watch", "seven_day": 10},
    {"verdict": "unknown"},
    {"verdict": "normal", "seven_day": 85},
    {"verdict": "normal", "seven_day": 90},
    {"verdict": "defer", "seven_day": 10},
    {"verdict": "stop_dev", "seven_day": 10},
])
def test_usage_refusal(tmp_path, monkeypatch, u):
    monkeypatch.setattr(ll, "_usage", lambda d: u)
    r = ll.acquire("mercury", os.getpid(), tmp_path, now=1000)
    assert not r["granted"] and r["holder"] is None


def _race(args):
    d, name, q, done = args
    q.put((name, ll.acquire(name, os.getpid(), d)["granted"]))
    done.wait(30)  # stay alive: an exited winner would be a dead pid and fair game for takeover


@pytest.mark.parametrize("seven_day,wins", [(50, 2), (70, 1)])
def test_concurrent_race_slots(tmp_path, monkeypatch, seven_day, wins):
    set_usage(monkeypatch, seven_day)
    ctx = mp.get_context("fork")  # children inherit the usage mock
    q, done = ctx.Queue(), ctx.Event()
    names = [f"sys{i}" for i in range(6)]
    procs = [ctx.Process(target=_race, args=((tmp_path, n, q, done),)) for n in names]
    [p.start() for p in procs]
    results = [q.get(timeout=30) for _ in names]
    done.set()
    [p.join() for p in procs]
    assert sum(g for _, g in results) == wins
    assert len(ll.status(tmp_path)["holders"]) == wins


def test_cli_exit_codes(tmp_path, capsys, mid):
    from cimcime.cli import _local_command as run

    me = str(os.getpid())
    base = ["--state-dir", str(tmp_path)]
    assert run(["learning-lock", "acquire", "--system", "leonardo", "--pid", me, *base]) == 0
    assert json.loads(capsys.readouterr().out)["granted"] is True
    assert run(["learning-lock", "acquire", "--system", "carmack", "--pid", me, *base]) == 3
    assert "tier-single" in json.loads(capsys.readouterr().out)["reason"]
    assert run(["learning-lock", "status", *base]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["holder"] == "leonardo" and list(out["holders"]) == ["leonardo"] and out["tier"] == "single"
    assert run(["learning-lock", "heartbeat", "--system", "leonardo", "--pid", me, *base]) == 0
    assert json.loads(capsys.readouterr().out)["tier"] == "single"
    assert run(["learning-lock", "release", "--system", "leonardo", "--pid", me, *base]) == 0
    assert json.loads(capsys.readouterr().out)["tier"] == "single"


@pytest.mark.parametrize("action", ["acquire", "heartbeat", "release"])
def test_cli_pid_required(tmp_path, capsys, action):
    from cimcime.cli import _local_command as run

    with pytest.raises(SystemExit) as e:
        run(["learning-lock", action, "--system", "leonardo", "--state-dir", str(tmp_path)])
    assert e.value.code == 2
    assert "--pid is required" in capsys.readouterr().err


@pytest.mark.parametrize("seven_day,tier", [(30, "low"), (59, "low"), (60, "single"), (84, "single"), (85, "closed")])
def test_tier_boundaries(tmp_path, monkeypatch, seven_day, tier):
    set_usage(monkeypatch, seven_day)
    assert ll.status(tmp_path)["tier"] == tier


# ---- arms: parallel categories of one learner (ADR-0025 arms amendment)


def test_holder_key_and_learner_of():
    assert ll.holder_key("leonardo") == "leonardo"
    assert ll.holder_key("leonardo", "practice-strategy") == "leonardo:practice-strategy"
    assert ll.learner_of("leonardo:practice-strategy") == "leonardo" and ll.learner_of("carmack") == "carmack"
    for bad in [("leo:x", None), ("leonardo", "a:b")]:
        with pytest.raises(ValueError):
            ll.holder_key(*bad)


def test_two_arms_of_one_learner_take_two_slots_at_low_usage(tmp_path):
    me = os.getpid()
    assert ll.acquire("leonardo", me, tmp_path, now=1000)["granted"]
    r = ll.acquire(ll.holder_key("leonardo", "practice-strategy"), me, tmp_path, now=1001)
    assert r["granted"] and set(r["holders"]) == {"leonardo", "leonardo:practice-strategy"}
    # both slots are taken: Carmack is refused (tier cap) and the arms keep running
    r = ll.acquire("carmack", me, tmp_path, now=1002)
    assert not r["granted"] and "busy" in r["reason"]


def test_second_arm_counts_against_the_tier_in_the_single_band(tmp_path, mid):
    me = os.getpid()
    assert ll.acquire("leonardo", me, tmp_path, now=1000)["granted"]
    r = ll.acquire("leonardo:practice-strategy", me, tmp_path, now=1001)
    assert not r["granted"] and "tier-single" in r["reason"]


def test_third_arm_of_one_learner_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(ll, "MAX_CONCURRENT", 3)
    me = os.getpid()
    assert ll.acquire("leonardo:a", me, tmp_path, now=1000)["granted"]
    assert ll.acquire("leonardo:b", me, tmp_path, now=1001)["granted"]
    r = ll.acquire("leonardo:c", me, tmp_path, now=1002)
    assert not r["granted"] and "arm-limit" in r["reason"]
    assert ll.acquire("carmack", me, tmp_path, now=1003)["granted"]  # other learners are not limited by Leonardo's arms


def test_arm_heartbeat_and_release_are_per_arm(tmp_path):
    me = os.getpid()
    ll.acquire("leonardo", me, tmp_path, now=1000)
    ll.acquire("leonardo:ps", me, tmp_path, now=1001)
    assert ll.heartbeat("leonardo:ps", me, tmp_path, now=1100)["ok"]
    assert ll.release("leonardo:ps", me, tmp_path)["ok"]
    assert list(ll.status(tmp_path)["holders"]) == ["leonardo"]


def test_arm_waiter_does_not_block_its_own_learner(tmp_path):
    me = os.getpid()
    ll.acquire("leonardo", me, tmp_path, now=1000)
    ll.acquire("carmack", me, tmp_path, now=1001)
    ll.release("leonardo", me, tmp_path)
    ll.acquire("leonardo:ps", me, tmp_path, now=1003)
    ll.release("leonardo:ps", me, tmp_path)
    ll.acquire("leonardo:ps", me, tmp_path, now=1004)  # sibling arm of the last holder's learner is not its own waiter
    assert "leonardo:ps" in ll.status(tmp_path)["holders"]


def test_cli_arm_flag(tmp_path, capsys):
    me = str(os.getpid())
    base = ["--state-dir", str(tmp_path), "--pid", me]
    assert ll.run(["acquire", "--system", "leonardo", "--arm", "practice-strategy", *base]) == 0
    assert "leonardo:practice-strategy" in json.loads(capsys.readouterr().out)["holders"]
    assert ll.run(["release", "--system", "leonardo", "--arm", "practice-strategy", *base]) == 0
    with pytest.raises(SystemExit):
        ll.run(["acquire", "--system", "leonardo:x", *base])


@pytest.mark.parametrize("verdict", ["normal", "watch"])
def test_leonardo_has_no_ceiling(tmp_path, monkeypatch, verdict):
    """Decision 1131: Leonardo is granted above the 85% learning ceiling."""
    set_usage(monkeypatch, 90, verdict)
    for system in ("leonardo", "leonardo:practice-strategy"):
        r = ll.acquire(system, os.getpid(), tmp_path, now=1000)
        assert r["granted"], r["reason"]
        ll.release(system, os.getpid(), tmp_path, now=1001)


@pytest.mark.parametrize("verdict", ["defer", "stop_dev", "unknown"])
def test_leonardo_refused_on_defer_stop_unknown(tmp_path, monkeypatch, verdict):
    set_usage(monkeypatch, 10, verdict)
    r = ll.acquire("leonardo", os.getpid(), tmp_path, now=1000)
    assert not r["granted"] and r["holder"] is None


def test_other_learners_keep_the_ceiling(tmp_path, monkeypatch):
    set_usage(monkeypatch, 90)
    until = usage_guard._expiry_ts(usage_guard.TEMP_EXEMPT_UNTIL)
    for system, now in (("mercury", until - 1), ("carmack", until), ("columbus", until), ("medici", until + 1)):
        r = ll.acquire(system, os.getpid(), tmp_path, now=now)
        assert not r["granted"] and "ceiling" in r["reason"]


@pytest.mark.parametrize("system", ["carmack", "carmack:arm", "columbus", "medici"])
def test_temp_exempt_learners_until_expiry(tmp_path, monkeypatch, system):
    """Queue 613: granted above 85% before the expiry, one holder at a time, never on defer/stop/unknown."""
    now = usage_guard._expiry_ts(usage_guard.TEMP_EXEMPT_UNTIL) - 10
    for verdict in ("defer", "stop_dev", "unknown"):
        set_usage(monkeypatch, 98, verdict)
        assert not ll.acquire(system, os.getpid(), tmp_path, now=now)["granted"]
    set_usage(monkeypatch, 97.9, "watch")
    r = ll.acquire(system, os.getpid(), tmp_path, now=now)
    assert r["granted"] and r["tier"] == "single"
    assert "tier-single" in ll.acquire("leonardo", os.getpid(), tmp_path, now=now)["reason"]
