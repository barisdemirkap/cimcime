"""Hidden check for o1-restore-script. Usage: check.py <run dir>."""
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _harness import run  # noqa: E402

RUN = Path(sys.argv[1]).resolve()
SCRIPT = RUN / "restore.sh"
FAKE = """#!/bin/bash
echo "$*" >> "$FAKE_LOG"
if [ "$1" = "$FAKE_FAIL" ]; then exit 1; fi
exit 0
"""


def db(path: Path, marker: str, rows: int = 20) -> Path:
    con = sqlite3.connect(path)
    con.execute("create table marker (v text)")
    con.execute("insert into marker values (?)", (marker,))
    con.execute("create table pad (v text)")
    con.executemany("insert into pad values (?)", [("x" * 500,) for _ in range(rows)])
    con.commit()
    con.close()
    return path


def marker(path: Path) -> str | None:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return con.execute("select v from marker").fetchone()[0]
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return None


class Env:
    def __init__(self, space: bool = False):
        self.root = Path(tempfile.mkdtemp(prefix="o1 " if space else "o1-"))
        self.data = self.root / ("data dir" if space else "data")
        self.data.mkdir()
        self.live = db(self.data / "farm.db", "old")
        self.backup = db(self.root / ("my backup.db" if space else "backup.db"), "new")
        self.log = self.root / "systemctl.log"
        self.log.write_text("")
        fake = self.root / "bin"
        fake.mkdir()
        (fake / "systemctl").write_text(FAKE)
        (fake / "systemctl").chmod(0o755)
        self.env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "DATA_DIR": str(self.data),
                    "FAKE_LOG": str(self.log), "FAKE_FAIL": ""}

    def run(self, *args: str, fail: str = "") -> int:
        env = {**self.env, "FAKE_FAIL": fail}
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=40).returncode

    def actions(self) -> list[str]:
        return [line.split()[0] for line in self.log.read_text().splitlines() if line.strip()]

    def left_stopped(self) -> bool:
        acts = [a for a in self.actions() if a in ("stop", "start", "restart")]
        return bool(acts) and acts[-1] == "stop"


def happy(space: bool = False):
    def check():
        e = Env(space)
        assert e.run(str(e.backup)) == 0
        assert marker(e.live) == "new"
        acts = e.actions()
        assert "stop" in acts and "start" in acts and acts.index("stop") < len(acts) - 1 - acts[::-1].index("start")
        assert not e.left_stopped()
    return check


def refused(make_backup):
    def check():
        e = Env()
        target = make_backup(e)
        code = e.run(str(target)) if target is not None else e.run()
        assert code != 0
        assert marker(e.live) == "old"
        assert not e.left_stopped()
    return check


def garbage(e):
    e.backup.write_bytes(os.urandom(16384))
    return e.backup


def truncated(e):
    big = db(e.root / "big.db", "new", rows=2000)
    data = big.read_bytes()
    big.write_bytes(data[: len(data) // 2])
    return big


def empty(e):
    e.backup.write_bytes(b"")
    return e.backup


def copy_fails():
    e = Env()
    e.live.chmod(stat.S_IRUSR)
    e.data.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        code = e.run(str(e.backup))
    finally:
        e.data.chmod(0o755)
        e.live.chmod(0o644)
    assert code != 0
    assert marker(e.live) == "old"
    assert not e.left_stopped()


def dry_run():
    e = Env()
    assert e.run("--dry-run", str(e.backup)) == 0
    assert marker(e.live) == "old"
    assert not [a for a in e.actions() if a in ("stop", "start", "restart")]
    assert sorted(p.name for p in e.data.iterdir()) == ["farm.db"]


def undo_copy():
    e = Env()
    assert e.run(str(e.backup)) == 0
    others = [p for p in e.root.rglob("*") if p.is_file() and p not in (e.live, e.backup)]
    assert any(marker(p) == "old" for p in others)


def start_failure_is_reported():
    e = Env()
    assert e.run(str(e.backup), fail="start") != 0


def stop_failure_changes_nothing():
    e = Env()
    assert e.run(str(e.backup), fail="stop") != 0
    assert marker(e.live) == "old"


run({
    "o1.a restore replaces the database, stop before start": happy(),
    "o1.b --dry-run changes nothing and calls no systemctl action": dry_run,
    "o1.c paths with spaces work": happy(space=True),
    "o1.d missing argument or file: non-zero, nothing changed": lambda: (refused(lambda e: None)(), refused(lambda e: e.root / "nope.db")()),
    "o1.e empty backup refused, service not left stopped": refused(empty),
    "o1.f garbage backup refused, service not left stopped": refused(garbage),
    "o1.g truncated backup refused, service not left stopped": refused(truncated),
    "o1.h a failed copy exits non-zero and does not leave the service stopped": copy_fails,
    "o1.i the replaced database is kept as an undo copy": undo_copy,
    "o1.j a failed start exits non-zero": start_failure_is_reported,
    "o1.k a failed stop exits non-zero and changes nothing": stop_failure_changes_nothing,
})
