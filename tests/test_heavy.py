"""The heavy-job gate (ADR-0026). Real processes, a temporary state dir, and waits on conditions with
generous limits: the machine that runs this can have a load of 50."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="kernel file locks and process groups")

ROOT = Path(__file__).resolve().parent.parent
SNIPPET = ROOT / "scripts" / "heavy-run.sh"
CLI = [sys.executable, "-m", "cimcime.cli", "heavy"]
LIMIT = 120  # seconds any single condition may take
# touch "$1", then stay until "$2" exists
HOLD = 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.1; done'
# a member of the job's group that ignores TERM would only slow a test down: these die on TERM
PY_SLEEP = "import sys,time,pathlib,os; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(600)"


def until(condition, what: str, limit: float = LIMIT):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"not reached in {limit} s: {what}")


def alive(pid: int) -> bool:
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def pid_in(path: Path) -> int:
    return int(until(lambda: path.exists() and path.read_text().strip(), f"pid in {path.name}"))


class Gate:
    def __init__(self, tmp: Path):
        self.tmp, self.state, self.procs, self.pids = tmp, tmp / "state", [], []
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CIMCIME_HEAVY")}
        self.env |= {"CIMCIME_STATE_DIR": str(self.state), "PYTHONPATH": str(ROOT / "src")}

    def start(self, *args, **env) -> subprocess.Popen:
        return self.popen([*CLI, *map(str, args)], **env)

    def popen(self, cmd, **env) -> subprocess.Popen:
        err = self.tmp / f"err-{len(self.procs)}"
        with open(err, "wb") as f:
            p = subprocess.Popen(cmd, env=self.env | env, stdout=subprocess.PIPE, stderr=f, cwd=self.tmp,
                                 start_new_session=True)
        p.err = err
        self.procs.append(p)
        return p

    def hold(self, name: str, *options, **env) -> subprocess.Popen:
        return self.start(*options, "--", "sh", "-c", HOLD, "sh", self.tmp / f"up-{name}", self.tmp / "go", **env)

    def up(self) -> int:
        return len(list(self.tmp.glob("up-*")))

    def release(self):
        (self.tmp / "go").touch()

    def log(self) -> list[dict]:
        path = self.state / "heavy.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def jobs(self) -> list[dict]:
        return [r for r in self.log() if "command" in r]


@pytest.fixture
def gate(tmp_path):
    g = Gate(tmp_path)
    yield g
    g.release()
    for p in g.procs:  # only what this test started; TERM lets a wrapper end its own group
        if p.poll() is None:
            p.terminate()
    for p in g.procs:
        try:
            p.wait(LIMIT)
        except subprocess.TimeoutExpired:
            p.kill()
        p.stdout.close()
    for pid in g.pids:
        if alive(pid):
            os.kill(pid, signal.SIGKILL)


def done(p: subprocess.Popen) -> int:
    return p.wait(LIMIT)


def output(p: subprocess.Popen) -> str:
    done(p)  # first, so that a job that never starts fails the test instead of hanging it
    return p.stdout.read().decode()


def test_six_jobs_never_exceed_four(gate):
    jobs = [gate.hold(str(i)) for i in range(6)]
    until(lambda: gate.up() == 4, "four jobs running")
    until(lambda: sum("waiting" in p.err.read_text() for p in jobs) == 2, "two jobs say they wait")
    time.sleep(2)
    assert gate.up() == 4
    gate.release()
    assert [done(p) for p in jobs] == [0] * 6
    assert gate.up() == 6
    assert all("granted 1" in p.err.read_text() for p in jobs)
    assert len(gate.jobs()) == 6 and max(r["wait_s"] for r in gate.jobs()) >= 2


def test_wide_job_starts_with_what_is_free(gate):
    for i in range(3):
        gate.hold(str(i))
    until(lambda: gate.up() == 3, "three jobs running")
    wide = gate.start("--cores", 4, "--", "sh", "-c", 'echo "$CIMCIME_HEAVY_CORES"')
    assert output(wide).strip() == "1"
    assert done(wide) == 0
    assert (gate.jobs()[0]["cores_asked"], gate.jobs()[0]["cores"]) == (4, 1)


def test_wide_job_gets_all_when_all_are_free(gate):
    wide = gate.start("--cores", 9, "--", "sh", "-c", 'echo "$CIMCIME_HEAVY_CORES"')
    assert output(wide).strip() == "4"
    assert done(wide) == 0


def orphan_job(gate, script: str) -> subprocess.Popen:
    """A four-unit job, so that whatever comes next must take one of its units."""
    return gate.start("--cores", 4, "--", sys.executable, "-c", script, gate.tmp / "leader", gate.tmp / "member")


SPAWN = ("import subprocess,sys; subprocess.Popen([sys.executable,'-c',{inner!r},sys.argv[2]]{extra});\n"
         "{leader}")


def test_killed_wrapper_next_job_waits_for_its_children(gate):
    holder = orphan_job(gate, SPAWN.format(inner=PY_SLEEP, extra="", leader=PY_SLEEP))
    leader, member = pid_in(gate.tmp / "leader"), pid_in(gate.tmp / "member")
    gate.pids += [leader, member]
    holder.kill()
    holder.wait()
    assert alive(leader) and alive(member)
    check = f'for p in {leader} {member}; do kill -0 $p 2>/dev/null && echo alive; done; echo started'
    nxt = gate.start("--", "sh", "-c", check)
    assert output(nxt).split() == ["started"]
    assert done(nxt) == 0
    assert any(r.get("event") == "ended-orphans" for r in gate.log())


def test_killed_wrapper_and_dead_leader(gate):
    """The leader is gone too: the members are recognised by the job id in their environment."""
    holder = orphan_job(gate, SPAWN.format(inner=PY_SLEEP, extra="", leader=PY_SLEEP))
    leader, member = pid_in(gate.tmp / "leader"), pid_in(gate.tmp / "member")
    gate.pids += [leader, member]
    holder.kill()
    holder.wait()
    os.kill(leader, signal.SIGKILL)
    until(lambda: not alive(leader), "leader gone")
    assert alive(member)
    assert done(gate.start("--", "true")) == 0
    assert not alive(member)


def test_orphan_on_another_unit_is_ended_too(gate):
    for i in range(3):
        gate.hold(str(i))
    until(lambda: gate.up() == 3, "units 0 to 2 busy")
    holder = gate.start("--", sys.executable, "-c", PY_SLEEP, gate.tmp / "orphan")
    orphan = pid_in(gate.tmp / "orphan")
    gate.pids.append(orphan)
    assert (gate.state / "heavy-unit-3").read_text()
    holder.kill()
    holder.wait()
    gate.release()
    assert [done(p) for p in gate.procs[:3]] == [0] * 3
    assert done(gate.start("--", "true")) == 0  # gets unit 0
    assert not alive(orphan)
    assert (gate.state / "heavy-unit-3").read_text() == ""


def test_own_session_survives(gate):
    holder = orphan_job(gate, SPAWN.format(inner=PY_SLEEP, extra=",start_new_session=True", leader=PY_SLEEP))
    leader, member = pid_in(gate.tmp / "leader"), pid_in(gate.tmp / "member")
    gate.pids += [leader, member]
    holder.kill()
    holder.wait()
    assert done(gate.start("--", "true")) == 0
    assert not alive(leader)
    assert alive(member)


def test_reused_group_number_is_not_killed(gate):
    """A record that names a live group with another start time: leave it, log it, start anyway."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True)
    try:
        gate.state.mkdir()
        old = time.time() - 86400
        for i in range(4):
            (gate.state / f"heavy-unit-{i}").write_text(
                json.dumps({"holder": 999999, "pgid": other.pid, "started": [old, old], "job": "x"}))
        assert done(gate.start("--", "true")) == 0
        assert other.poll() is None
        assert done(gate.start("--", "true")) == 0
        # one record in four unit files, two later jobs: said once
        assert [r["pgid"] for r in gate.log() if r.get("event") == "not-killed"] == [other.pid]
    finally:
        other.kill()
        other.wait()


@pytest.mark.skipif(sys.platform != "darwin", reason="only macOS ps hides the environment of system programs")
def test_group_of_only_system_programs_is_not_killed(gate):
    """Dead leader, and /bin/sh and sleep do not show the job id: in doubt nothing is killed."""
    spawn = ("import os,subprocess,sys,time; subprocess.Popen(['/bin/sh','-c','echo $$ > \"$1\"; while :; do sleep 1; "
             "done','sh',sys.argv[2]]); open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(600)")
    holder = orphan_job(gate, spawn)
    leader, member = pid_in(gate.tmp / "leader"), pid_in(gate.tmp / "member")
    gate.pids += [leader, member]
    holder.kill()
    holder.wait()
    os.kill(leader, signal.SIGKILL)
    until(lambda: not alive(leader), "leader gone")
    assert done(gate.start("--", "true")) == 0
    assert alive(member)
    assert any(r.get("event") == "not-killed" and r["pgid"] == leader for r in gate.log())


def record(gate, pgid: int, started: list[float]):
    gate.state.mkdir()
    for i in range(4):
        (gate.state / f"heavy-unit-{i}").write_text(
            json.dumps({"holder": 999999, "pgid": pgid, "started": started, "job": "x"}))


def test_foreign_group_with_a_dead_leader_is_not_killed(gate):
    other = gate.popen([sys.executable, "-c", SPAWN.format(inner=PY_SLEEP, extra="", leader=PY_SLEEP),
                        gate.tmp / "leader", gate.tmp / "member"])
    member = pid_in(gate.tmp / "member")
    gate.pids.append(member)
    other.kill()
    other.wait()
    record(gate, other.pid, [time.time() - 60, time.time()])
    assert done(gate.start("--", "true")) == 0
    assert alive(member)
    assert any(r.get("event") == "not-killed" and r["pids"] == [member] for r in gate.log())


def test_the_gate_never_ends_its_own_group(gate):
    """The record fits in every other way: this group, and the start time of its leader."""
    wait = 'while [ ! -e recorded ]; do sleep 0.1; done; exec "$@"'
    p = gate.popen(["sh", "-c", wait, "sh", *CLI, "--", "sh", "-c", "echo ran"])
    record(gate, p.pid, [time.time() - 60, time.time()])
    (gate.tmp / "recorded").touch()
    assert output(p).split() == ["ran"]
    assert done(p) == 0
    assert any(r.get("event") == "not-killed" and r["pgid"] == p.pid for r in gate.log())


def test_nothing_is_killed_when_ps_fails(gate):
    other = gate.popen([sys.executable, "-c", PY_SLEEP, gate.tmp / "other"])
    pid_in(gate.tmp / "other")
    record(gate, other.pid, [time.time() - 60, time.time()])
    (gate.tmp / "bin").mkdir()
    (gate.tmp / "bin" / "ps").write_text("#!/bin/sh\nexit 1\n")
    (gate.tmp / "bin" / "ps").chmod(0o755)
    assert done(gate.start("--", "true", PATH=f"{gate.tmp / 'bin'}:{os.environ['PATH']}")) == 0
    assert other.poll() is None
    assert any(r.get("event") == "not-killed" and r["pids"] == [] for r in gate.log())


def test_leftovers_of_a_finished_job_are_ended(gate):
    script = f"import subprocess,sys,time,os; subprocess.Popen([sys.executable,'-c',{PY_SLEEP!r},sys.argv[1]])\n" \
             "while not (os.path.exists(sys.argv[1]) and os.path.getsize(sys.argv[1])): time.sleep(.1)"
    p = gate.start("--", sys.executable, "-c", script, gate.tmp / "left")
    assert done(p) == 0
    left = pid_in(gate.tmp / "left")
    gate.pids.append(left)
    assert not alive(left)


def test_an_empty_group_gets_no_signal(gate):
    """Its number is free again, so a signal could reach a stranger."""
    spy = ("import sys; from cimcime import heavy; heavy._end_group = lambda *a: print('signalled') or True; "
           "sys.exit(heavy.run(['--', 'sh', '-c', 'exit 6']))")
    p = gate.popen([sys.executable, "-c", spy])
    assert output(p) == ""
    assert done(p) == 6
    assert all((gate.state / f"heavy-unit-{i}").read_text() == "" for i in range(4))


def test_nested_call_runs_at_once(gate):
    """All four units belong to the outer job, so a nested call that queued would never return."""
    inner = " ".join(f"'{a}'" for a in CLI)
    p = gate.start("--cores", 4, "--", "sh", "-c", f"{inner} -- sh -c 'echo in $CIMCIME_HEAVY_CORES; exit 5'")
    assert done(p) == 5
    assert output(p).split() == ["in", "4"]
    assert [bool(r.get("nested")) for r in gate.jobs()] == [True, False]


def test_dead_holder_is_not_nested(gate):
    gone = subprocess.Popen(["true"])
    gone.wait()
    assert done(gate.start("--", "true", CIMCIME_HEAVY_HOLDER=str(gone.pid))) == 0
    assert "nested" not in gate.jobs()[0]


def test_time_limit_counts_from_the_grant(gate):
    for i in range(4):
        gate.hold(str(i))
    until(lambda: gate.up() == 4, "all units busy")
    late = gate.start("--timeout", 3, "--", sys.executable, "-c", PY_SLEEP, gate.tmp / "late")
    until(lambda: "waiting" in late.err.read_text(), "the job waits")
    time.sleep(4)  # longer than its limit
    assert late.poll() is None
    gate.release()
    assert done(late) == 124
    row = next(r for r in gate.jobs() if r["exit"] == 124)
    assert row["timed_out"] and row["wait_s"] >= 4 and row["run_s"] >= 3
    if (gate.tmp / "late").exists():
        assert not alive(pid_in(gate.tmp / "late"))


def test_time_limit_kills_what_ignores_term(gate):
    script = ("import os,signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(os.getpid(), flush=True); "
              "time.sleep(600)")
    p = gate.start("--timeout", 15, "--", sys.executable, "-c", script)
    child = int(p.stdout.readline())
    gate.pids.append(child)
    assert done(p) == 124
    assert not alive(child)
    assert gate.jobs()[0]["run_s"] >= 25


def test_term_to_the_wrapper_ends_the_group(gate):
    for sig, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130)):
        mark = gate.tmp / f"pid-{code}"
        p = gate.start("--", sys.executable, "-c", PY_SLEEP, mark)
        child = pid_in(mark)
        gate.pids.append(child)
        p.send_signal(sig)
        assert done(p) == code
        assert not alive(child)


def test_exit_codes(gate):
    assert done(gate.start("--", "sh", "-c", "exit 7")) == 7
    assert done(gate.start("--", "sh", "-c", "kill -9 $$")) == 137
    assert done(gate.start("--", "no-such-command-here")) == 127
    assert [r["exit"] for r in gate.jobs()] == [7, 137, 127]
    assert done(gate.start("sh", "-c", "exit 0")) == 2  # no "--"


def test_priority_and_group(gate):
    script = "import os; print(os.nice(0), os.getpgrp() == os.getpid(), os.environ['CIMCIME_HEAVY_HOLDER'])"
    p = gate.start("--", sys.executable, "-c", script)
    nice, own_group, holder = output(p).split()
    assert (int(nice), own_group, int(holder)) == (max(5, os.nice(0)), "True", p.pid)
    assert done(p) == 0


def test_off_switch(gate):
    p = gate.start("--", "sh", "-c", 'echo "[$CIMCIME_HEAVY_CORES]"; exit 3', CIMCIME_HEAVY_OFF="1")
    assert done(p) == 3
    assert output(p).strip() == "[]"
    assert not gate.state.exists()


@pytest.mark.parametrize("off", ["1", "0"])
def test_deleted_working_directory(gate, off):
    script = 'mkdir gone && cd gone && rmdir ../gone && exec "$@"'
    p = gate.popen(["/bin/sh", "-c", script, "sh", *CLI, "--", "/bin/sh", "-c", "echo ran; exit 3"],
                   CIMCIME_HEAVY_OFF=off)
    assert done(p) == 3, p.err.read_text()
    assert output(p).split() == ["ran"]
    assert [r["repo"] for r in gate.jobs()] == ([] if off == "1" else ["?"])


def test_unusable_state_dir(gate):
    gate.state.write_text("a file, not a folder")
    p = gate.start("--", "sh", "-c", "echo ran; exit 4")
    assert done(p) == 4
    assert output(p).split() == ["ran"]
    assert "warning" in p.err.read_text()


def test_log_and_report(gate):
    busy = "import time\nwhile time.process_time() < 1: pass"
    assert done(gate.start("--", sys.executable, "-c", busy)) == 0
    row = gate.jobs()[0]
    assert set(row) == {"time", "repo", "command", "cores_asked", "cores", "wait_s", "run_s", "cpu_s", "exit",
                        "timed_out", "load_start", "load_end"}
    assert row["cpu_s"] >= 1 and len(row["command"]) <= 200
    with open(gate.state / "heavy.log", "a") as f:
        f.write("not json\n")
        f.write(json.dumps(row | {"time": "2020-01-01T00:00:00+00:00", "repo": "/x/ancient"}) + "\n")
        f.write(json.dumps(row | {"repo": "/x/wide", "cores": 2, "run_s": 100, "cpu_s": 150}) + "\n")
    p = gate.start("report", "--hours", 1)
    out = output(p)
    assert done(p) == 0
    assert "0.75" in next(line for line in out.splitlines() if "wide" in line)
    assert "ancient" not in out


# --- scripts/heavy-run.sh -------------------------------------------------------------------------

def snippet(gate, *args, **env):
    return gate.popen(["/bin/sh", str(SNIPPET), *map(str, args)], HOME=str(gate.tmp), **env)


@pytest.fixture
def cimcime(gate):
    path = gate.tmp / "cimcime"
    path.write_text(f'#!/bin/sh\necho $$ > "{gate.tmp}/wrapper"\nexec "{sys.executable}" -m cimcime.cli "$@"\n')
    path.chmod(0o755)
    return str(path)


def runs(gate) -> int:
    path = gate.tmp / "runs"
    return len(path.read_text().splitlines()) if path.exists() else 0


FAIL = 'echo x >> runs; exit 9'


def test_snippet_through_the_gate_runs_a_failing_command_once(gate, cimcime):
    p = snippet(gate, "--cores", 2, "--", "sh", "-c", FAIL, CIMCIME_BIN=cimcime)
    assert done(p) == 9
    assert runs(gate) == 1
    assert "warning" not in p.err.read_text()
    assert (gate.jobs()[0]["exit"], gate.jobs()[0]["cores"]) == (9, 2)
    assert done(snippet(gate, "--", "no-such-command-here", CIMCIME_BIN=cimcime)) == 127
    assert len(gate.jobs()) == 2


def test_snippet_without_cimcime(gate):
    p = snippet(gate, "--cores", 2, "--timeout", 60, "--", "sh", "-c", FAIL, PATH="/usr/bin:/bin")
    assert done(p) == 9
    assert runs(gate) == 1
    assert "warning" in p.err.read_text()


def test_snippet_with_a_broken_cimcime(gate):
    broken = gate.tmp / "broken"
    broken.write_text("#!/bin/sh\necho no module >&2\nexit 1\n")
    broken.chmod(0o755)
    p = snippet(gate, "--", "sh", "-c", FAIL, CIMCIME_BIN=str(broken))
    assert done(p) == 9
    assert runs(gate) == 1
    assert "warning" in p.err.read_text()


def test_snippet_off_switch_never_calls_cimcime(gate):
    spy = gate.tmp / "spy"
    spy.write_text("#!/bin/sh\ntouch called\nexit 1\n")
    spy.chmod(0o755)
    p = snippet(gate, "--cores", 2, "--", "sh", "-c", FAIL, CIMCIME_BIN=str(spy), CIMCIME_HEAVY_OFF="1")
    assert done(p) == 9
    assert runs(gate) == 1
    assert not (gate.tmp / "called").exists()


def test_snippet_stopped_while_waiting_does_not_run_the_command(gate, cimcime):
    for i in range(4):
        gate.hold(str(i))
    until(lambda: gate.up() == 4, "all units busy")
    p = snippet(gate, "--", "sh", "-c", FAIL, CIMCIME_BIN=cimcime)
    until(lambda: "waiting" in p.err.read_text(), "the job waits")
    p.terminate()
    assert done(p) == 143
    assert runs(gate) == 0


def test_snippet_wrapper_killed_while_waiting_does_not_run_the_command(gate, cimcime):
    for i in range(4):
        gate.hold(str(i))
    until(lambda: gate.up() == 4, "all units busy")
    p = snippet(gate, "--", "sh", "-c", FAIL, CIMCIME_BIN=cimcime)
    until(lambda: "waiting" in p.err.read_text(), "the job waits")
    os.kill(pid_in(gate.tmp / "wrapper"), signal.SIGKILL)
    assert done(p) == 137
    assert runs(gate) == 0


def test_snippet_wrapper_killed_after_the_start_does_not_run_it_again(gate, cimcime):
    script = 'echo x >> runs; echo $$ > child; exec sleep 600'
    p = snippet(gate, "--", "sh", "-c", script, CIMCIME_BIN=cimcime)
    gate.pids.append(pid_in(gate.tmp / "child"))
    os.kill(pid_in(gate.tmp / "wrapper"), signal.SIGKILL)
    assert done(p) == 137
    assert runs(gate) == 1


def test_snippet_passes_stdin_and_term(gate, cimcime):
    data = gate.tmp / "in"
    data.write_text("hello\n")
    p = gate.popen(["/bin/sh", "-c", f'exec /bin/sh "{SNIPPET}" -- cat < "{data}"'], CIMCIME_BIN=cimcime)
    assert done(p) == 0 and p.stdout.read() == b"hello\n"
    p = snippet(gate, "--", sys.executable, "-c", PY_SLEEP, gate.tmp / "child", CIMCIME_BIN=cimcime)
    child = pid_in(gate.tmp / "child")
    gate.pids.append(child)
    p.terminate()
    assert done(p) == 143
    assert not alive(child)


def test_snippet_ctrl_c_while_python_starts(gate):
    """sh starts a background child with INT ignored, and Python sets its own handler only after start-up."""
    slow = gate.tmp / "slow"
    slow.write_text(f'#!/bin/sh\ntouch starting\n"{sys.executable}" -c "import time; time.sleep(15)"\n'
                    f'exec "{sys.executable}" -m cimcime.cli "$@"\n')
    slow.chmod(0o755)
    p = snippet(gate, "--", "sh", "-c", FAIL, CIMCIME_BIN=str(slow))
    until((gate.tmp / "starting").exists, "cimcime is starting")
    p.send_signal(signal.SIGINT)
    assert done(p) == 130
    assert runs(gate) == 0


def test_snippet_ctrl_c_ends_a_running_job(gate, cimcime):
    p = snippet(gate, "--", sys.executable, "-c", PY_SLEEP, gate.tmp / "child", CIMCIME_BIN=cimcime)
    child = pid_in(gate.tmp / "child")
    gate.pids.append(child)
    p.send_signal(signal.SIGINT)
    assert done(p) == 130
    assert not alive(child)


def test_snippet_without_a_temporary_file(gate, cimcime):
    (gate.tmp / "bin").mkdir()
    (gate.tmp / "bin" / "mktemp").write_text("#!/bin/sh\nexit 1\n")
    (gate.tmp / "bin" / "mktemp").chmod(0o755)
    p = snippet(gate, "--", "sh", "-c", FAIL, CIMCIME_BIN=cimcime, PATH=f"{gate.tmp / 'bin'}:{os.environ['PATH']}")
    assert done(p) == 9
    assert runs(gate) == 1
    err = p.err.read_text()
    assert "temporary file" in err and "not found" not in err


def test_snippet_is_plain_sh():
    if shutil.which("dash"):
        subprocess.run(["dash", "-n", str(SNIPPET)], check=True)
    assert os.access(SNIPPET, os.X_OK)
