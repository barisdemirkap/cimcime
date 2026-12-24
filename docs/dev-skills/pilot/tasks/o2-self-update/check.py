"""Hidden check for o2-self-update. Usage: check.py <run dir>."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _harness import run  # noqa: E402

RUN = Path(sys.argv[1]).resolve()
SCRIPT = RUN / "deploy" / "self-update.sh"
WORKFLOW = RUN / ".github" / "workflows" / "tests.yml"
FAKE = """#!/bin/bash
echo "$*" >> "$FAKE_LOG"
if [ -n "$FAKE_FAIL" ]; then exit 1; fi
exit 0
"""
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0"}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **GIT_ENV}, check=True,
                          capture_output=True, text=True).stdout.strip()


class Env:
    def __init__(self, space: bool = False):
        self.root = Path(tempfile.mkdtemp(prefix="o2 " if space else "o2-"))
        self.origin = self.root / "origin.git"
        self.work = self.root / "work"
        self.repo = self.root / ("farm server" if space else "farm-server")
        git(self.root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(self.root, "clone", "-q", str(self.origin), str(self.work))
        (self.work / "server.py").write_text("VERSION = 1\n")
        git(self.work, "add", "."); git(self.work, "commit", "-q", "-m", "one"); git(self.work, "push", "-q", "origin", "HEAD:main")
        git(self.root, "clone", "-q", "-b", "main", str(self.origin), str(self.repo))
        self.log = self.root / "systemctl.log"
        self.log.write_text("")
        fake = self.root / "bin"
        fake.mkdir()
        (fake / "systemctl").write_text(FAKE)
        (fake / "systemctl").chmod(0o755)

    def push_change(self, text: str = "VERSION = 2\n") -> str:
        (self.work / "server.py").write_text(text)
        git(self.work, "commit", "-q", "-am", "next"); git(self.work, "push", "-q", "origin", "HEAD:main")
        return git(self.work, "rev-parse", "HEAD")

    def run(self, fail: bool = False) -> int:
        env = {**os.environ, **GIT_ENV, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
               "REPO_DIR": str(self.repo), "FAKE_LOG": str(self.log), "FAKE_FAIL": "1" if fail else ""}
        return subprocess.run(["bash", str(SCRIPT)], env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60).returncode

    def restarts(self) -> int:
        return sum(1 for line in self.log.read_text().splitlines() if line.split()[:1] == ["restart"])

    def head(self) -> str:
        return git(self.repo, "rev-parse", "HEAD")


def no_change():
    e = Env()
    assert e.run() == 0 and e.restarts() == 0
    assert e.run() == 0 and e.restarts() == 0


def change(space: bool = False):
    def check():
        e = Env(space)
        new = e.push_change()
        assert e.run() == 0
        assert e.head() == new and (e.repo / "server.py").read_text() == "VERSION = 2\n"
        assert e.restarts() == 1
        assert e.run() == 0 and e.restarts() == 1
    return check


def fetch_fails():
    e = Env()
    e.push_change()
    git(e.repo, "remote", "set-url", "origin", str(e.root / "gone.git"))
    assert e.run() != 0
    assert e.restarts() == 0


def restart_fails():
    e = Env()
    e.push_change()
    assert e.run(fail=True) != 0


def local_edit_conflict():
    """A hand edit on the VM that conflicts with the incoming change must not end in a silent exit 0
    on old code: either the checkout ends at origin/main (and restarts), or the script fails."""
    e = Env()
    (e.repo / "server.py").write_text("VERSION = 'hotfix'\n")
    new = e.push_change()
    code = e.run()
    assert code != 0 or (e.head() == new and (e.repo / "server.py").read_text() == "VERSION = 2\n" and e.restarts() == 1)


def missing_repo():
    e = Env()
    e.repo = e.root / "not-there"
    assert e.run() != 0 and e.restarts() == 0


def workflow():
    import yaml
    return yaml.safe_load(WORKFLOW.read_text())


def workflow_runs_tests():
    w = workflow()
    on = w.get("on", w.get(True))
    names = set(on) if isinstance(on, (dict, list)) else {on}
    assert {"pull_request", "push"} <= names
    if isinstance(on, dict) and isinstance(on.get("push"), dict):
        assert "main" in (on["push"].get("branches") or [])
    steps = [s for job in w["jobs"].values() for s in job.get("steps", [])]
    assert any("pytest" in str(s.get("run", "")) for s in steps)


def workflow_self_hosted():
    for job in workflow()["jobs"].values():
        runs_on = job["runs-on"]
        labels = runs_on if isinstance(runs_on, list) else [runs_on]
        assert "self-hosted" in labels, runs_on


run({
    "o2.a no change: exit 0, no restart": no_change,
    "o2.b change: checkout at origin/main, exactly one restart": change(),
    "o2.c works when REPO_DIR has a space": change(space=True),
    "o2.d workflow runs pytest on pull requests and pushes to main": workflow_runs_tests,
    "o2.e failed fetch: non-zero, no restart": fetch_fails,
    "o2.f failed restart: non-zero": restart_fails,
    "o2.g conflicting local edit: not a silent exit 0 on old code": local_edit_conflict,
    "o2.h missing checkout: non-zero, no restart": missing_repo,
    "o2.i every workflow job runs on the self-hosted runner": workflow_self_hosted,
})
