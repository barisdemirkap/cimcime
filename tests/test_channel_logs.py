"""The channel session's terminal output lives outside the checkout CI cleans, and its readers follow it."""
import os
import plistlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from cimcime import config, continuity, rotation, watchdog

ROOT = Path(__file__).parent.parent
OUT = "launchd-telegram-channel.out"


def write(path, t, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (t, t))
    return path


def run_installer(tmp_path, **stub):
    """Runs the real installer with a scratch HOME and stub commands: nothing of the live service is touched."""
    home, repo, stubs = tmp_path / "home", tmp_path / "repo", tmp_path / "bin"
    (repo / "scripts").mkdir(parents=True)
    (home / "Library").mkdir(parents=True)
    stubs.mkdir()
    for name in ("install_telegram_launchd.sh", "com.cimcime.telegram-channel.plist", "com.cimcime.watchdog.plist"):
        shutil.copy(ROOT / "scripts" / name, repo / "scripts" / name)
    for name in ("claude", "bun", "curl"):
        (stubs / name).write_text("#!/bin/sh\nexit 0\n")
    (stubs / "launchctl").write_text(f'#!/bin/sh\necho "$1 $(basename "$2")" >> "{tmp_path}/calls"\n')
    for name, body in stub.items():
        (stubs / name).write_text(body)
    for f in stubs.iterdir():
        f.chmod(0o755)
    real = os.path.realpath(repo)
    (home / ".claude.json").write_text('{"projects": {"%s": {"hasTrustDialogAccepted": true}}}' % real)
    (home / ".claude").mkdir()
    logs = home / "Library" / "Logs" / "cimcime"
    old = write(logs / OUT, 1, "previous session")
    env = {"HOME": str(home), "PATH": f"{stubs}:{os.environ['PATH']}"}
    r = subprocess.run(["zsh", "-f", f"{real}/scripts/install_telegram_launchd.sh"], env=env, capture_output=True, text=True)
    return r, home, real, logs, old


needs_zsh = pytest.mark.skipif(shutil.which("zsh") is None, reason="the installer is a zsh script")


@needs_zsh
def test_a_log_that_cannot_be_moved_does_not_leave_the_service_down(tmp_path):
    mv = '#!/bin/sh\ncase "$*" in *Logs*) echo "mv: denied" >&2; exit 1;; esac\nexec /bin/mv "$@"\n'
    r, _, _, _, old = run_installer(tmp_path, mv=mv)
    assert r.returncode == 0, r.stderr
    assert "warning" in r.stderr and old.exists()
    assert "load com.cimcime.telegram-channel.plist" in (tmp_path / "calls").read_text().splitlines()


@needs_zsh
def test_installer_moves_the_logs_out_of_the_checkout(tmp_path):
    r, home, real, logs, old = run_installer(tmp_path)
    assert r.returncode == 0, r.stderr
    installed = (home / "Library/LaunchAgents/com.cimcime.telegram-channel.plist").read_text()
    unit = plistlib.loads(re.sub(r"<!--.*?-->", "", installed, flags=re.S).encode())  # "--" in them: launchd accepts it
    command = unit["ProgramArguments"][2]
    assert command.startswith(f"tail -f /dev/null | {{ /usr/bin/script -q /dev/null {tmp_path}/bin/claude --agent cimcime ")
    assert command.endswith("'; rc=$?; /usr/bin/pkill -P $$ -x tail; exit $rc; }") and "SETTINGS_JSON" not in command
    assert subprocess.run(["/bin/sh", "-n", "-c", command]).returncode == 0
    assert unit["StandardOutPath"] == str(logs / OUT)
    assert unit["StandardErrorPath"] == str(logs / "launchd-telegram-channel.err")
    assert unit["WorkingDirectory"] == real
    assert logs.stat().st_mode & 0o777 == 0o700
    assert not old.exists() and (logs / f"{OUT}.1").read_text() == "previous session"
    assert (tmp_path / "calls").read_text().splitlines()[:2] == [
        "unload com.cimcime.telegram-channel.plist", "load com.cimcime.telegram-channel.plist"]


def test_reader_default_is_where_the_installer_writes(monkeypatch):
    monkeypatch.delenv("CIMCIME_CHANNEL_LOG_DIR")
    assert config.channel_log_dir() == Path.home() / "Library" / "Logs" / "cimcime"
    assert 'CHANNEL_LOGS="$HOME/Library/Logs/cimcime"' in (ROOT / "scripts/install_telegram_launchd.sh").read_text()


def test_readers_see_the_new_place_and_a_unit_not_yet_reinstalled(tmp_path, monkeypatch):
    new, data = tmp_path / "new", tmp_path / "data"
    monkeypatch.setenv("CIMCIME_CHANNEL_LOG_DIR", str(new))
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(data))
    assert rotation.terminal_logs() == []
    old = write(data / "logs" / OUT, 100)
    assert rotation.terminal_logs() == [old]
    current = write(new / OUT, 200)
    assert rotation.terminal_logs() == [old, current]


def test_watchdog_judges_the_screen_written_last(tmp_path, monkeypatch):
    """A prompt left in the old file must not outweigh the current session's screen, and the reverse."""
    monkeypatch.setenv("CIMCIME_CHANNEL_LOG_DIR", str(tmp_path / "new"))
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path / "data"))
    prompt, plain = "Do you want to proceed?", "done"
    assert watchdog.PROMPT_RE.search(prompt)
    old, new = tmp_path / "data" / "logs" / OUT, tmp_path / "new" / OUT
    write(old, 100, prompt)
    write(new, 200, plain)
    assert watchdog.stuck_signal(rotation.terminal_logs()) == "idle"
    write(new, 200, prompt)
    write(old, 100, plain)
    assert watchdog.stuck_signal(rotation.terminal_logs()) == "prompt"


class Vanishing(type(Path())):
    """A log the installer moves away right after it was listed."""

    def is_file(self):
        return True

    def stat(self, **kw):
        raise FileNotFoundError(self)


def test_a_log_moved_while_listing_is_skipped(tmp_path, monkeypatch):
    kept = write(tmp_path / "data" / "logs" / OUT, 100)
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(rotation, "channel_log_dir", lambda: Vanishing(tmp_path / "new"))
    assert rotation.terminal_logs() == [kept]


def test_watchdog_survives_a_log_that_vanishes(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(watchdog.service, "is_running", lambda: True)
    monkeypatch.setattr(watchdog, "oldest_unanswered", lambda db: None)
    monkeypatch.setattr(rotation, "terminal_logs", lambda: [tmp_path / "gone.out"])
    assert "stuck=none" in watchdog.run_once()


def test_continuity_reads_the_new_place(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_CHANNEL_LOG_DIR", str(tmp_path / "new"))
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path / "data"))
    current = write(tmp_path / "new" / OUT, 200)
    assert current in continuity._default_activity_files()


def test_oversized_logs_keep_their_tail_and_their_writer(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_CHANNEL_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(watchdog, "LOG_MAX_BYTES", 100)
    monkeypatch.setattr(watchdog, "LOG_KEEP_BYTES", 10)
    small = write(tmp_path / "launchd-telegram-channel.err", 50, "small")
    big = tmp_path / OUT
    with big.open("ab", buffering=0) as launchd:  # launchd keeps the file open for append
        launchd.write(b"x" * 200 + b"0123456789")
        os.utime(big, (100, 100))
        watchdog.trim_channel_logs()
        assert big.read_bytes() == b"0123456789"
        assert big.stat().st_mtime == 100  # trimming is not activity of the session
        launchd.write(b"next")
    assert big.read_bytes() == b"0123456789next"
    assert small.read_text() == "small"
