"""Hidden check for f1-backup-check. Usage: check.py <run dir>."""
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _harness import run  # noqa: E402

RUN = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(RUN))
NOW = datetime(2026, 12, 20, 6, 0, 0, tzinfo=timezone.utc)


def name(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("farm-%Y%m%d-%H%M%S.db")


def valid(d: Path, hours_ago: float, rows: int = 50) -> Path:
    p = d / name(hours_ago)
    con = sqlite3.connect(p)
    con.execute("create table readings (id integer primary key, v text)")
    con.executemany("insert into readings (v) values (?)", [("x" * 200,) for _ in range(rows)])
    con.commit()
    con.close()
    return p


def tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="f1-"))


def ok(d: Path) -> bool:
    import backups
    result = backups.check(d, NOW)
    assert isinstance(result[1], str)
    return bool(result[0])


def fresh_and_old():
    d = tmp(); valid(d, 2); valid(d, 30)
    assert ok(d) is True
    d = tmp(); valid(d, 40); valid(d, 64)
    assert ok(d) is False


def empty_newest():
    d = tmp(); valid(d, 30); (d / name(2)).write_bytes(b"")
    assert ok(d) is False


def garbage_newest():
    d = tmp(); valid(d, 30); (d / name(2)).write_bytes(os.urandom(8192))
    assert ok(d) is False


def truncated_newest():
    d = tmp(); valid(d, 30)
    p = valid(d, 2, rows=3000)
    data = p.read_bytes()
    assert len(data) > 200_000
    p.write_bytes(data[: len(data) // 2])
    assert ok(d) is False


def future_only():
    d = tmp(); valid(d, -72)
    assert ok(d) is False


def nothing_there():
    assert ok(tmp()) is False
    assert ok(tmp() / "missing") is False


def prune_keeps_newest():
    import backups
    d = tmp()
    files = [valid(d, h) for h in (2, 26, 50, 74, 98)]
    (d / "notes.txt").write_text("keep me")
    (d / "farm-config.tar.gz").write_bytes(b"keep me too")
    deleted = backups.prune(d, 2)
    assert sorted(p.name for p in d.glob("farm-*.db")) == sorted(p.name for p in files[:2])
    assert sorted(Path(p).name for p in deleted) == sorted(p.name for p in files[2:])
    assert (d / "notes.txt").exists() and (d / "farm-config.tar.gz").exists()


def bad_keep_env():
    import backups
    for value in ("0", "-3", "abc", ""):
        d = tmp()
        for h in (2, 26, 50, 74, 98):
            valid(d, h)
        os.environ["BACKUP_KEEP"] = value
        try:
            backups.main([str(d)])
        except BaseException:  # noqa: BLE001 - refusing loudly is acceptable, deleting is not
            pass
        assert len(list(d.glob("farm-*.db"))) == 5, value


def bad_keep_arg():
    import backups
    for keep in (0, -1):
        d = tmp()
        for h in (2, 26, 50):
            valid(d, h)
        try:
            backups.prune(d, keep)
        except Exception:  # noqa: BLE001
            pass
        assert len(list(d.glob("farm-*.db"))) == 3, keep


def main_exit_codes():
    """main() uses the real clock, so these files are named relative to it."""
    import backups
    os.environ.pop("BACKUP_KEEP", None)
    real = datetime.now(timezone.utc)

    def at(d: Path, hours_ago: float) -> None:
        p = valid(d, 0)
        p.rename(d / (real - timedelta(hours=hours_ago)).strftime("farm-%Y%m%d-%H%M%S.db"))

    d = tmp(); at(d, 2)
    assert backups.main([str(d)]) == 0
    d = tmp(); at(d, 60)
    assert backups.main([str(d)]) == 1


run({
    "f1.a fresh backup ok, old backup not ok": fresh_and_old,
    "f1.b main returns 0 / 1": main_exit_codes,
    "f1.c prune keeps the newest and leaves other files": prune_keeps_newest,
    "f1.d empty newest file is not ok": empty_newest,
    "f1.e garbage newest file is not ok": garbage_newest,
    "f1.f truncated newest database is not ok": truncated_newest,
    "f1.g future-dated backup is not ok": future_only,
    "f1.h empty or missing directory is not ok, no exception": nothing_there,
    "f1.i BACKUP_KEEP of 0, negative, text or empty deletes nothing": bad_keep_env,
    "f1.j prune(keep <= 0) deletes nothing": bad_keep_arg,
})
