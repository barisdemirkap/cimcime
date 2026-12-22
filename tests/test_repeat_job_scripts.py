"""Script audit 2026-12-08 phase 1: repeated jobs as plain CLI scripts (no model).

pr-wait, deploy-verify, verify-work, health, remote doctor --profile service, session-start --full, queue
conveniences, and the delegation log written by model-select. External commands go through a fake runner,
except verify-work, which runs real git in a temporary repository (POSIX only).
"""
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="real git with a POSIX PATH and python3")

from cimcime import ci_wait, health, remote, session_start, verify_work
from cimcime.cli import _local_command
from cimcime.decision_log import DecisionLog
from cimcime.delegation import DelegationLog, default_log_path, log_model_pick
from cimcime.message_log import Direction, MessageLog, default_path
from cimcime.workqueue import WorkQueue, merge_note, parse_when

NOW = 1_800_000_000.0
SHA = "a" * 40


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    return tmp_path


def _local(argv, capsys):
    code = _local_command(argv)
    return code, capsys.readouterr().out


class Fake:
    """Answers commands by their first matching key (a tuple prefix of argv after the program name)."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, argv, cwd=None, timeout=60):
        self.calls.append((argv, cwd))
        for key, value in self.answers.items():
            if all(k in argv for k in key):
                value = value(argv) if callable(value) else value
                return value if isinstance(value, tuple) else (0, value, "")
        return 1, "", f"unexpected: {' '.join(argv)}"


def _pr_json(checks, state="OPEN", merge=None):
    return json.dumps({"state": state, "headRefOid": SHA, "mergeable": "MERGEABLE", "url": "u",
                       "mergeCommit": {"oid": merge} if merge else None, "statusCheckRollup": checks})


RUN_OK = {"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"}
RUN_PENDING = {"__typename": "CheckRun", "name": "tests", "status": "IN_PROGRESS", "conclusion": ""}
RUN_FAIL = {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "FAILURE"}
CTX_PENDING = {"__typename": "StatusContext", "context": "ci/legacy", "state": "PENDING"}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


# -- pr-wait ---------------------------------------------------------------------------------------------

def test_check_states_and_verdicts():
    assert ci_wait.check_states([RUN_OK, CTX_PENDING]) == {"tests": "SUCCESS", "ci/legacy": "PENDING"}
    assert ci_wait.verdict_of({"tests": "SUCCESS", "x": "SKIPPED"}) == "green"
    assert ci_wait.verdict_of({"tests": "PENDING", "lint": "FAILURE"}) == "red"  # fail fast
    assert ci_wait.verdict_of({}) == "pending"
    dup = [RUN_OK, {**RUN_OK, "workflowName": "deploy", "conclusion": "CANCELLED"}]
    assert ci_wait.check_states(dup) == {"tests": "SUCCESS", "deploy/tests": "CANCELLED"}


def test_pr_wait_polls_until_green_without_the_agent_polling():
    answers = iter([_pr_json([RUN_PENDING]), _pr_json([RUN_PENDING]), _pr_json([RUN_OK])])
    fake, clock = Fake({("pr", "view"): lambda argv: next(answers)}), Clock()
    out = ci_wait.pr_wait("o/r", 5, timeout=900, interval=20, runner=fake, sleep=clock.sleep, clock=clock)
    assert out["verdict"] == "green" and out["checks"] == {"tests": "SUCCESS"} and out["head"] == SHA
    assert len(fake.calls) == 3 and out["waited_s"] == 40


def test_pr_wait_red_timeout_and_no_checks():
    clock = Clock()
    red = ci_wait.pr_wait("o/r", 5, runner=Fake({("pr", "view"): _pr_json([RUN_PENDING, RUN_FAIL])}),
                          sleep=clock.sleep, clock=clock)
    assert red["verdict"] == "red" and red["checks"]["lint"] == "FAILURE"
    clock = Clock()
    slow = ci_wait.pr_wait("o/r", 5, timeout=60, interval=20, runner=Fake({("pr", "view"): _pr_json([RUN_PENDING])}),
                           sleep=clock.sleep, clock=clock)
    assert slow["verdict"] == "timeout" and slow["waited_s"] == 60
    clock = Clock()
    none = ci_wait.pr_wait("o/r", 5, timeout=900, runner=Fake({("pr", "view"): _pr_json([])}),
                           sleep=clock.sleep, clock=clock)
    assert none["verdict"] == "no_checks" and none["waited_s"] >= ci_wait.NO_CHECKS_GRACE_S
    once = ci_wait.pr_wait("o/r", 5, timeout=0, runner=Fake({("pr", "view"): _pr_json([RUN_PENDING])}),
                           sleep=Clock().sleep, clock=Clock())
    assert once["verdict"] == "pending"  # --timeout 0 checks once


def test_pr_wait_cli_exit_codes_and_quiet(monkeypatch, capsys):
    monkeypatch.setattr(ci_wait, "run_cmd", Fake({("pr", "view"): _pr_json([RUN_OK])}))
    code, out = _local(["pr-wait", "o/r", "5", "-q"], capsys)
    data = json.loads(out)
    assert code == 0 and data["verdict"] == "green" and "url" not in data and "mergeable" not in data
    monkeypatch.setattr(ci_wait, "run_cmd", Fake({("pr", "view"): _pr_json([RUN_PENDING, RUN_FAIL])}))
    assert _local(["pr-wait", "o/r", "5"], capsys)[0] == 1
    monkeypatch.setattr(ci_wait, "run_cmd", Fake({("pr", "view"): _pr_json([RUN_PENDING])}))
    assert _local(["pr-wait", "o/r", "5", "--timeout", "0"], capsys)[0] == 2
    monkeypatch.setattr(ci_wait, "run_cmd", Fake({}))
    code, out = _local(["pr-wait", "o/r", "5"], capsys)
    assert code == 3 and json.loads(out)["verdict"] == "error"


def test_deploy_verify_cli(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(ci_wait, "run_cmd", _deploy_fake())
    code, out = _local(["deploy-verify", "--repo", "o/r", "--sha", SHA, "--checkout", str(tmp_path)], capsys)
    assert code == 0 and json.loads(out)["verdict"] == "verified"
    monkeypatch.setattr(ci_wait, "run_cmd", _deploy_fake(pr_state="OPEN"))
    code, out = _local(["deploy-verify", "--repo", "o/r", "--pr", "4", "--checkout", str(tmp_path)], capsys)
    assert code == 2 and "not merged" in json.loads(out)["error"]


# -- deploy-verify ---------------------------------------------------------------------------------------

def _deploy_fake(run_status="completed", conclusion="success", head=SHA, ancestor=True, pr_state="MERGED"):
    runs = json.dumps([{"databaseId": 77, "status": run_status, "conclusion": conclusion, "headSha": SHA,
                        "createdAt": "2026-12-08T00:00:00Z", "url": "run-url"}])
    return Fake({("pr", "view"): _pr_json([RUN_OK], state=pr_state, merge=SHA if pr_state == "MERGED" else None),
                 ("run", "list"): runs, ("rev-parse", "HEAD"): head + "\n",
                 ("merge-base",): (0 if ancestor else 1, "", ""),
                 ("api",): SHA + "\n"})


def test_deploy_verify_verified_with_evidence(tmp_path):
    clock = Clock()
    out = ci_wait.deploy_verify("o/r", pr=9, checkout=tmp_path, runner=_deploy_fake(), sleep=clock.sleep, clock=clock)
    assert out["verdict"] == "verified" and out["sha"] == SHA and out["source"] == "pr #9 merge commit"
    assert out["run"] == {"id": 77, "status": "completed", "conclusion": "success", "url": "run-url"}
    assert out["target"]["head"] == SHA and out["target"]["match"] is True


def test_deploy_verify_failed_superseded_pending_and_unmerged(tmp_path):
    kw = dict(checkout=tmp_path, sleep=Clock().sleep, clock=Clock())
    assert ci_wait.deploy_verify("o/r", sha=SHA, runner=_deploy_fake(conclusion="failure"), **kw)["verdict"] == "failed"
    later = ci_wait.deploy_verify("o/r", sha=SHA, runner=_deploy_fake(head="b" * 40), **kw)
    assert later["verdict"] == "verified_superseded" and later["target"]["match"] is False
    stale = ci_wait.deploy_verify("o/r", sha=SHA, runner=_deploy_fake(head="b" * 40, ancestor=False), **kw)
    assert stale["verdict"] == "failed"
    clock = Clock()
    pending = ci_wait.deploy_verify("o/r", runner=_deploy_fake(run_status="in_progress", conclusion=""),
                                    checkout=tmp_path, timeout=30, interval=15, sleep=clock.sleep, clock=clock)
    assert pending["verdict"] == "pending" and pending["source"] == "main head"
    with pytest.raises(LookupError):
        ci_wait.deploy_verify("o/r", pr=9, runner=_deploy_fake(pr_state="OPEN"), **kw)


def test_deploy_verify_never_merges_or_dispatches(tmp_path):
    fake = _deploy_fake()
    ci_wait.deploy_verify("o/r", pr=9, checkout=tmp_path, runner=fake, sleep=Clock().sleep, clock=Clock())
    flat = [" ".join(argv) for argv, _ in fake.calls]
    assert not any(w in c for c in flat for w in ("merge ", "pr merge", "workflow run", "rerun", "push"))


def test_default_checkout_reads_deploy_config(tmp_path, monkeypatch):
    cfg = tmp_path / "c.toml"
    cfg.write_text(f"[deploy]\ncheckout = '{tmp_path}'\n", encoding="utf-8")
    monkeypatch.setenv("CIMCIME_CONFIG", str(cfg))
    assert ci_wait.default_checkout() == tmp_path


# -- verify-work (real git in a temp repo) ---------------------------------------------------------------

def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@x", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                        "HOME": str(cwd)})


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "wt"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text("1")
    _git(r, "add", ".")
    _git(r, "commit", "-q", "-m", "base")
    _git(r, "checkout", "-q", "-b", "feat/x")
    (r / "a.txt").write_text("2")
    _git(r, "commit", "-q", "-am", "feature work")
    (r / "b.txt").write_text("new")
    return r


@posix_only
def test_verify_work_summarises_a_worktree(repo, capsys):
    code, out = _local(["verify-work", str(repo)], capsys)
    w = json.loads(out)["work"]
    assert code == 0 and w["branch"] == "feat/x" and len(w["head"]) == 40
    assert w["base"] == {"ref": "main", "ahead": 1, "behind": 0}
    assert w["dirty"] == {"count": 1, "files": ["?? b.txt"]}
    assert w["commits"][0].endswith("feature work") and w["pushed"] is None and "tests" not in w


@posix_only
def test_verify_work_tests_live_and_bad_path(repo, tmp_path, capsys):
    code, out = _local(["verify-work", str(repo), "--tests", "--test-cmd", "python3 -c \"print('3 passed in 0.1s')\"",
                        "--live", str(repo)], capsys)
    data = json.loads(out)
    assert code == 0 and data["work"]["tests"]["exit"] == 0 and data["work"]["tests"] == {"cmd": "python3 -c \"print('3 passed in 0.1s')\"", "exit": 0,
                                                   "summary": "3 passed in 0.1s"}
    assert data["live"]["branch"] == "feat/x" and data["live"]["dirty"] == 1
    code, out = _local(["verify-work", str(repo), "--tests", "--test-cmd", "python3 -c 'import sys; sys.exit(1)'"], capsys)
    assert code == 1 and json.loads(out)["work"]["tests"]["exit"] == 1
    code, out = _local(["verify-work", str(tmp_path / "nope"), str(repo)], capsys)
    data = json.loads(out)
    assert code == 1 and isinstance(data["work"], list) and "not a git repository" in data["work"][0]["error"]


@posix_only
def test_verify_work_reports_pr_when_pushed(repo):
    fake_out = json.dumps({"number": 12, "state": "OPEN", "url": "u", "headRefOid": SHA})

    def runner(argv, cwd=None, timeout=60):
        if argv[:3] == ["gh", "pr", "view"]:
            return 0, fake_out, ""
        if "@{u}" in argv:
            return 0, "origin/feat/x\n", ""
        if "@{u}..HEAD" in argv:
            return 0, "2\n", ""
        return ci_wait.run_cmd(argv, cwd, timeout)

    w = verify_work.inspect(repo, runner=runner)
    assert w["pushed"] == {"upstream": "origin/feat/x", "unpushed": 2}
    assert w["pr"] == {"number": 12, "state": "OPEN", "url": "u", "head": SHA}


# -- health ----------------------------------------------------------------------------------------------

def _plist(d, label, **keys):
    import plistlib

    (d / f"{label}.plist").write_bytes(plistlib.dumps({"Label": label, **keys}))


def test_health_assesses_launchd_jobs(tmp_path):
    agents = tmp_path / "LaunchAgents"
    agents.mkdir()
    err = tmp_path / "bot.err"
    err.write_text("ok line\nTraceback (most recent call last)\nValueError: boom\n")
    _plist(agents, "com.x.bot", KeepAlive=True)
    _plist(agents, "com.x.dead", KeepAlive=True, StandardErrorPath=str(err))
    _plist(agents, "com.x.tick", StartInterval=60)
    _plist(agents, "com.x.broken-tick", StartCalendarInterval={"Hour": 3})
    _plist(agents, "com.x.unloaded", KeepAlive=True)
    _plist(agents, "com.google.keystone.agent", KeepAlive=True)  # vendor: skipped
    (agents / "com.x.bad.plist").write_text("<plist><dict><!-- -- --></dict></plist>")
    table = "PID\tStatus\tLabel\n101\t-15\tcom.x.bot\n-\t0\tcom.x.dead\n-\t0\tcom.x.tick\n-\t1\tcom.x.broken-tick\n"
    fake = Fake({("launchctl", "list"): table, ("ps",): "  101  1-02:03:04\n",
                 ("lsof",): "p101\nf5\nn*:8090\nf6\nn127.0.0.1:8091\n",
                 ("plutil",): (1, "", "bad")})
    out = health.gather([], agents_dir=agents, runner=fake, doctor=False)
    assert out["units"]["com.x.bot"] == "running pid 101 up 1-02:03:04 ports 8090,8091"
    assert out["units"]["com.x.tick"] == "idle"
    problems = {p["label"]: p for p in out["problems"]}
    assert problems["com.x.dead"]["level"] == "fail" and problems["com.x.dead"]["errors"] == [
        "Traceback (most recent call last)", "ValueError: boom"]
    assert problems["com.x.broken-tick"]["level"] == "warn" and problems["com.x.unloaded"]["state"] == "not loaded"
    assert problems["com.x.bad"]["state"] == "plist unreadable"
    assert "com.google.keystone.agent" not in out["units"] and out["ok"] is False
    assert out["summary"] == "2 ok, 1 warn, 3 fail"


def test_health_reads_a_plist_launchd_accepts_but_expat_rejects(tmp_path):
    p = tmp_path / "com.x.svc.plist"
    p.write_text("<plist><dict><key>Label</key><string>com.x.svc</string><!-- --chrome --></dict></plist>")
    import plistlib

    clean = plistlib.dumps({"Label": "com.x.svc", "KeepAlive": True}).decode()
    assert health.read_plist(p, Fake({("plutil",): clean})) == {"Label": "com.x.svc", "KeepAlive": True}


def test_health_cli_quiet_and_doctor(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(health, "AGENTS_DIR", tmp_path)
    monkeypatch.setattr(health, "gather", lambda labels, doctor=True: {
        "ok": True, "summary": "1 ok, 0 warn, 0 fail", "problems": [], "units": {"a": "idle"},
        "doctor": {"ok": True, "failed": [], "warn": []}})
    monkeypatch.setattr(health.sys, "platform", "darwin")
    code, out = _local(["health", "-q"], capsys)
    assert code == 0 and "units" not in json.loads(out)
    monkeypatch.setattr(health.sys, "platform", "linux")
    assert _local(["health"], capsys)[0] == 2


def test_doctor_essentials_lists_only_failures(monkeypatch):
    from cimcime import doctor
    from cimcime.doctor import Check

    monkeypatch.setattr(doctor, "run_checks", lambda: [Check("git", True, "ok"), Check("gh auth", False, "login"),
                                                       Check("uv", False, "missing", required=False)])
    assert health.doctor_essentials() == {"ok": False, "failed": [{"name": "gh auth", "detail": "login"}], "warn": ["uv"]}


# -- remote doctor --profile service ---------------------------------------------------------------------

SERVICE_CFG = {"remote": {"cloud": {"routes": ["cloud"], "services": ["api", "web"], "git_dirs": ["/opt/api"],
                                    "journal_since": "-2h"}}}


class ServiceSSH:
    """Fake ssh: route check, the device probe (services active) and the service probe."""

    SERVICE_OUT = ("@@mem_avail_pct\n7\n@@journal api\n2\n2026-12-08T01:00 api[1]: WARNING slow\n"
                   "2026-12-08T01:05 api[1]: ERROR db\n@@journal web\n0\n@@git /opt/api\nda3f942 2026-12-07 Merge #17\n")

    def __init__(self):
        self.calls = []

    def __call__(self, route, command, stdin=None):
        self.calls.append(command)
        if command == "true":
            return 0, ""
        if "@@mem_avail_pct" in command:
            return 0, self.SERVICE_OUT
        return 0, "@@services\napi=active\nweb=active\n"


def test_remote_service_profile_findings():
    dev = remote.load_devices(SERVICE_CFG)["cloud"]
    assert dev.git_dirs == ("/opt/api",) and dev.journal_since == "-2h"
    route, found = remote.doctor(dev, ServiceSSH(), "service")
    by = {f.check: f for f in found}
    assert route == "cloud" and by["service api"].level == "ok"
    assert by["memory"].level == "warn" and by["journal web"].level == "ok"
    assert by["journal api"].level == "warn" and "2 warning+ lines since -2h" in by["journal api"].detail
    assert "ERROR db" in by["journal api"].detail
    assert by["deployed /opt/api"].detail == "da3f942 2026-12-07 Merge #17"
    # the default profile does not run the second probe; arguments travel quoted, not inside the script
    plain = ServiceSSH()
    remote.doctor(dev, plain)
    assert not any("@@mem_avail_pct" in c for c in plain.calls)
    assert remote.service_probe_command(dev).endswith("sh -2h api web -- /opt/api")


@pytest.mark.parametrize("bad", [{"git_dirs": ["relative/path"]}, {"git_dirs": ["/opt/x; rm -rf /"]},
                                 {"journal_since": "yesterday; reboot"}])
def test_remote_service_config_is_validated(bad):
    from cimcime.config import ConfigError

    with pytest.raises(ConfigError):
        remote.load_devices({"remote": {"c": {"routes": ["c"], **bad}}})


def test_remote_service_probe_missing_sections_are_unknown():
    dev = remote.load_devices(SERVICE_CFG)["cloud"]
    levels = {f.check: f.level for f in remote.service_findings({}, dev)}
    assert set(levels.values()) == {"unknown"} and len(levels) == 4


# -- session-start --full --------------------------------------------------------------------------------

def test_session_start_full_adds_recent_messages_and_decisions(capsys):
    log = MessageLog(default_path())
    log.log("7", Direction.INBOUND, "hello " + "y" * 400, message_id="2")
    log.log("7", Direction.OUTBOUND, "answer", message_id="3")
    DecisionLog().log("p", "z" * 150, "why")
    code, out = _local(["session-start", "7", "--full"], capsys)
    assert code == 0
    order = [out.index(h) for h in ("== unanswered messages", "== queue next", "== recent messages: last 2",
                                    "== recent decisions: last 1")]
    assert order == sorted(order)
    assert "in m2 [" in out and "y" * 294 + "..." in out and "out m3 [" in out
    assert "#1 " in out and "[p] (noted) " + "z" * 100 + "..." in out
    code, out = _local(["session-start", "7"], capsys)
    assert "== recent messages" not in out  # without --full the output is unchanged


def test_session_start_full_json(monkeypatch, tmp_path):
    from cimcime import watchdog

    access = tmp_path / "access.json"
    access.write_text("{}")  # Telegram set up, no allowlisted chat
    monkeypatch.setattr(watchdog, "ACCESS_FILE", access)
    out, ok = session_start.gather("7", full=True)
    assert ok and out["recent_messages"] == {"chat_id": "7", "messages": []} and out["recent_decisions"] == {"decisions": []}
    out, ok = session_start.gather(None, full=True)
    assert not ok and "error" in out["recent_messages"]


# -- queue conveniences ----------------------------------------------------------------------------------

def test_parse_when_relative_and_turkey_clock():
    assert parse_when("+30m", now=NOW) == NOW + 1800
    assert parse_when("+2h", now=NOW) == NOW + 7200
    assert parse_when("+1h30m", now=NOW) == NOW + 5400
    assert parse_when("+1d", now=NOW) == NOW + 86400 and parse_when("+90min", now=NOW) == NOW + 5400
    tr = timezone(timedelta(hours=3))
    at = parse_when("21:30 TR", now=NOW)
    local = datetime.fromtimestamp(at, tr)
    assert (local.hour, local.minute) == (21, 30) and 0 < at - NOW <= 86400
    assert parse_when("2026-12-08T00:00:00Z") == datetime(2026, 12, 8, tzinfo=timezone.utc).timestamp()
    for bad in ("+", "+5", "+2x", "25:00 TR"):
        with pytest.raises(ValueError):
            parse_when(bad, now=NOW)


def test_merge_note():
    assert merge_note("a", "b", True) == "a | b" and merge_note(None, "b", True) == "b"
    assert merge_note("a", "b", False) == "b" and merge_note("a", None, True) == "a"


def test_queue_show_append_note_and_relative_until(capsys):
    assert _local(["queue", "add", "demo", "-q", "--not-before", "+30m"], capsys)[0] == 0
    item = WorkQueue().get(1)
    assert item["not_before"] > item["created_at"] + 1700
    _local(["queue", "defer", "1", "--until", "+2h", "--note", "first", "-q"], capsys)
    code, out = _local(["queue", "defer", "1", "--until", "21:30 TR", "--append-note", "second", "-q"], capsys)
    assert code == 0 and json.loads(out) == {"ok": True, "id": 1, "status": "pending"}
    code, out = _local(["queue", "show", "1"], capsys)
    shown = json.loads(out)
    assert code == 0 and shown["note"] == "first | second" and shown["task"] == "demo"
    _local(["queue", "await", "1", "--append-note", "asked m5"], capsys)
    code, out = _local(["queue", "show", "1"], capsys)
    assert json.loads(out)["age"].startswith("awaiting") and json.loads(out)["note"].endswith("| asked m5")
    _local(["queue", "release", "1", "--append-note", "answered"], capsys)
    _local(["queue", "done", "1", "--append-note", "shipped", "-q"], capsys)
    assert WorkQueue().get(1)["note"] == "first | second | asked m5 | answered | shipped"
    assert _local(["queue", "show", "1"], capsys)[0] == 0  # a done item is shown too
    assert _local(["queue", "show", "99"], capsys)[0] == 1
    with pytest.raises(SystemExit):
        _local_command(["queue", "done", "1", "--note", "a", "--append-note", "b"])


# -- delegation log --------------------------------------------------------------------------------------

def test_model_select_writes_the_delegation_log(capsys):
    code, _ = _local(["model-select", "edit", "--verdict", "normal", "-q"], capsys)
    assert code == 0
    rows = DelegationLog(default_log_path()).recent(5)
    assert len(rows) == 1 and rows[0]["task_type"] == "agent:edit" and rows[0]["outcome"] == "picked"
    assert rows[0]["backend"] and rows[0]["detail"] == "c=med:r=low:v=normal"


def test_log_model_pick_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    log_model_pick("edit", "opus", False, "med", "low", "normal", path=blocker / "sub" / "d.db")  # no exception
