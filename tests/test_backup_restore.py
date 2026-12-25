"""scripts/backup-dbs.sh keeps the user config, and scripts/restore-backup.sh proves a backup restores.

Board run 20261207-134425-e965 (sweep S3): the nightly backup copied the databases and queue.json but not
cimcime.toml, and no restore had ever been shown to work. Both scripts run here against a fake HOME, so
nothing real is read or written.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BACKUP = REPO / "scripts" / "backup-dbs.sh"
RESTORE = REPO / "scripts" / "restore-backup.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("sqlite3"), reason="bash scripts with the sqlite3 CLI"
)


def _db(path: Path, rows: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, text TEXT)")
    con.executemany("INSERT INTO messages(text) VALUES (?)", [(r,) for r in rows])
    con.commit()
    con.close()


def _config_path(home: Path) -> Path:
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "cimcime" / "cimcime.toml"
    return home / ".config" / "cimcime" / "cimcime.toml"


@pytest.fixture()
def fake_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    _db(home / ".claude" / "channels" / "telegram" / "messages.db", ["hello", "world"])
    _db(home / ".claude" / "channels" / "telegram" / "memory.db", ["chunk"])
    queue = home / ".local" / "state" / "cimcime" / "queue.json"
    queue.parent.mkdir(parents=True, exist_ok=True)
    queue.write_text('{"items": []}\n', encoding="utf-8")
    cfg = _config_path(home)
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('repo = "someone/something"\n\n[models]\nfable = false\n', encoding="utf-8")
    return home


def _env(home: Path, tmp_path: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CIMCIME_") and k != "XDG_CONFIG_HOME"}
    env.update(HOME=str(home), CIMCIME_BACKUP_DIR=str(tmp_path / "backups"),
               CIMCIME_BACKUP_LOG=str(tmp_path / "backup.log"))
    return env


def _run_backup(home: Path, tmp_path: Path) -> Path:
    r = subprocess.run(["bash", str(BACKUP)], env=_env(home, tmp_path), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr + (tmp_path / "backup.log").read_text()
    (dest,) = list((tmp_path / "backups").iterdir())
    return dest


def test_backup_copies_the_user_config(fake_home: Path, tmp_path: Path) -> None:
    dest = _run_backup(fake_home, tmp_path)
    assert (dest / "cimcime.toml").read_text() == _config_path(fake_home).read_text()
    assert (dest / "queue.json").is_file()
    assert (dest / "cimcime-messages.db").is_file()


def test_backup_copies_the_job_log_and_the_usage_history(fake_home: Path, tmp_path: Path) -> None:
    state = fake_home / ".local" / "state" / "cimcime"
    _db(state / "jobs.db", ["job"])
    _db(state / "usage-history.db", ["reading"])
    dest = _run_backup(fake_home, tmp_path)
    for name, row in (("cimcime-jobs", "job"), ("cimcime-usage-history", "reading")):
        con = sqlite3.connect(dest / f"{name}.db")
        assert con.execute("SELECT text FROM messages").fetchall() == [(row,)]
        con.close()


def test_backup_takes_cimcime_config_env_over_the_default_path(fake_home: Path, tmp_path: Path) -> None:
    other = tmp_path / "elsewhere.toml"
    other.write_text('repo = "a/b"\n', encoding="utf-8")
    env = _env(fake_home, tmp_path) | {"CIMCIME_CONFIG": str(other)}
    assert subprocess.run(["bash", str(BACKUP)], env=env, capture_output=True).returncode == 0
    (dest,) = list((tmp_path / "backups").iterdir())
    assert (dest / "cimcime.toml").read_text() == 'repo = "a/b"\n'


def test_restore_into_a_scratch_dir_reproduces_every_file(fake_home: Path, tmp_path: Path) -> None:
    dest = _run_backup(fake_home, tmp_path)
    scratch = tmp_path / "scratch"
    r = subprocess.run(["bash", str(RESTORE), str(dest), str(scratch)], capture_output=True, text=True,
                       env=_env(fake_home, tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    con = sqlite3.connect(scratch / "cimcime-messages.db")
    assert [t for (t,) in con.execute("SELECT text FROM messages ORDER BY id")] == ["hello", "world"]
    con.close()
    assert (scratch / "cimcime.toml").read_text() == _config_path(fake_home).read_text()
    assert (scratch / "queue.json").read_text() == '{"items": []}\n'
    assert "restore ok" in r.stdout
    # a successful restore leaves the drill marker `cimcime doctor` reads
    assert (fake_home / ".local" / "state" / "cimcime" / "backups" / "restore-drill").is_file()
    # the live files are untouched
    assert _config_path(fake_home).is_file()


def test_restore_refuses_a_non_empty_target(fake_home: Path, tmp_path: Path) -> None:
    dest = _run_backup(fake_home, tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "keep.txt").write_text("x")
    r = subprocess.run(["bash", str(RESTORE), str(dest), str(scratch)], capture_output=True, text=True)
    assert r.returncode != 0
    assert (scratch / "keep.txt").read_text() == "x"


def test_restore_fails_on_a_corrupt_database(fake_home: Path, tmp_path: Path) -> None:
    dest = _run_backup(fake_home, tmp_path)
    (dest / "cimcime-memory.db").write_bytes(b"not a database at all" * 100)
    r = subprocess.run(["bash", str(RESTORE), str(dest), str(tmp_path / "scratch")], capture_output=True, text=True,
                       env=_env(fake_home, tmp_path))
    assert r.returncode != 0
    assert "FAIL cimcime-memory" in r.stdout
    assert not (fake_home / ".local" / "state" / "cimcime" / "backups" / "restore-drill").exists()


def test_restore_fails_on_an_unreadable_config(fake_home: Path, tmp_path: Path) -> None:
    dest = _run_backup(fake_home, tmp_path)
    (dest / "cimcime.toml").write_text("this is = = not toml\n", encoding="utf-8")
    r = subprocess.run(["bash", str(RESTORE), str(dest), str(tmp_path / "scratch")], capture_output=True, text=True)
    assert r.returncode != 0
    assert "FAIL cimcime.toml" in r.stdout
