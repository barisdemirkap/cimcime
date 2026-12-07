"""Memory mode in the channel render, and the non-live drill unit for spike S6 (memory plan section 9).

Legacy must render byte for byte what it rendered before the mode existed: the live unit must not change
when this code is merged. The drill unit has its own label, scratch state and config, no `--channels` and
the Telegram plugin off (a second poller on the bot token would take messages from the live session)."""
from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest

from cimcime import service

# launchd units and the drill are macOS/POSIX only (os.getuid, POSIX paths in the plist).
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="launchd drill is macOS/POSIX only")


def _spec(**kw):
    return service.Spec(Path("/work"), "/bin/claude", "/bin/cimcime", "/bin:/usr/bin", Path("/logs"), "opus", **kw)


def _old_claude_args(spec) -> list[str]:
    """claude_args exactly as it was before memory modes (commit be0e503)."""
    args = [spec.claude, "--agent", "cimcime", "--settings", service.CHANNEL_SETTINGS,
            "--channels", "plugin:telegram@claude-plugins-official", "--append-system-prompt", service.CHANNEL_PROMPT]
    if spec.model:
        args += ["--model", spec.model]
    return args + [service.STARTUP_PROMPT]


OLD_LAUNCHD = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.cimcime.telegram-channel</string>
  <key>ProgramArguments</key>
  <array><string>/bin/sh</string><string>-c</string><string>{cmd}</string></array>
  <key>WorkingDirectory</key><string>/work</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/bin:/usr/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/logs/channel.out</string>
  <key>StandardErrorPath</key><string>/logs/channel.err</string>
</dict>
</plist>
"""


def test_legacy_render_is_unchanged() -> None:
    from xml.sax.saxutils import escape

    spec = _spec()
    assert spec.claude_args() == _old_claude_args(spec)
    cmd = "tail -f /dev/null | /usr/bin/script -q /dev/null " + " ".join(service._sh_quote(a) for a in _old_claude_args(spec))
    assert service.render_launchd_channel(spec) == OLD_LAUNCHD.format(cmd=escape(cmd))


def test_compact_adds_autocompact_and_three_hooks() -> None:
    args = _spec(memory_mode="compact", hard_tokens=150_000).claude_args()
    assert args[args.index("--autocompact") + 1] == "150000"
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings["enabledPlugins"] == {"telegram@claude-plugins-official": True}
    hooks = settings["hooks"]
    assert hooks["PreCompact"][0]["hooks"][0]["command"] == "/bin/cimcime memory-snapshot --hook"
    assert hooks["PostCompact"][0]["hooks"][0]["command"] == "/bin/cimcime memory-compact --hook"
    assert hooks["SessionStart"][0]["matcher"] == "compact"
    assert hooks["SessionStart"][0]["hooks"][0]["command"] == "/bin/cimcime handoff --latest --hook"
    assert args[-1] == service.STARTUP_PROMPT  # the startup prompt is unchanged in compact


def test_compact_without_hard_tokens_is_refused() -> None:
    with pytest.raises(service.ServiceError):
        _spec(memory_mode="compact", hard_tokens=0).claude_args()
    with pytest.raises(service.ServiceError):
        _spec(memory_mode="compact", hard_tokens=50_000).claude_args()  # Claude Code minimum is 100k


def test_memory_settings_from_config(monkeypatch, tmp_path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text('[memory]\nmode = "compact"\nhard_tokens = 250000\n')
    monkeypatch.setenv("CIMCIME_CONFIG", str(cfg))
    monkeypatch.delenv("CIMCIME_MEMORY_MODE", raising=False)
    assert service.memory_settings() == ("compact", 250_000)
    cfg.write_text('repo = "a/b"\n')
    assert service.memory_settings() == ("legacy", 0)


# --- drill unit -------------------------------------------------------------------------------------


def _drill(tmp_path, mode="legacy", hard=0):
    return service.drill_spec(_spec(), tmp_path, memory_mode=mode, hard_tokens=hard)


def test_drill_unit_is_never_the_live_unit(tmp_path) -> None:
    spec = _drill(tmp_path)
    text = service.render_launchd_channel(spec)
    assert "<string>com.cimcime.drill-channel</string>" in text
    assert service.CHANNEL_LABEL not in text
    args = spec.claude_args()
    assert "--channels" not in args
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings["enabledPlugins"] == {"telegram@claude-plugins-official": False}
    assert args[args.index("--model") + 1] == service.DRILL_MODEL
    assert args[-1] == service.DRILL_PROMPT
    assert f"<key>CIMCIME_STATE_DIR</key><string>{tmp_path / 'state'}</string>" in text
    assert f"<key>CIMCIME_CONFIG</key><string>{tmp_path / 'cimcime.toml'}</string>" in text
    assert f"<key>WorkingDirectory</key><string>{tmp_path / 'work'}</string>" in text
    assert str(tmp_path / "logs" / "channel.out") in text


def test_drill_compact_differs_only_by_the_mode(tmp_path) -> None:
    legacy = _drill(tmp_path).claude_args()
    compact = _drill(tmp_path, "compact", 150_000).claude_args()
    assert "--autocompact" in compact and "--autocompact" not in legacy
    assert json.loads(compact[compact.index("--settings") + 1])["hooks"]
    assert [a for a in compact if a not in ("--autocompact", "150000") and not a.startswith("{")] == \
           [a for a in legacy if not a.startswith("{")]


def test_install_drill_touches_only_the_drill_label(tmp_path) -> None:
    calls = []
    agents = tmp_path / "LaunchAgents"
    path = service.install_drill(_drill(tmp_path), agents_dir=agents, run=lambda cmd, check=True: calls.append(cmd))
    assert path == agents / "com.cimcime.drill-channel.plist"
    assert [p.name for p in agents.iterdir()] == ["com.cimcime.drill-channel.plist"]
    assert all(service.CHANNEL_LABEL not in " ".join(c) for c in calls)
    assert any(c[:2] == ["launchctl", "load"] for c in calls)
    service.uninstall_drill(agents_dir=agents, run=lambda cmd, check=True: calls.append(cmd))
    assert list(agents.iterdir()) == []


def test_drill_refuses_a_live_label(tmp_path) -> None:
    spec = _drill(tmp_path)
    live = service.Spec(**{**spec.__dict__, "label": service.CHANNEL_LABEL})
    with pytest.raises(service.ServiceError):
        service.install_drill(live, agents_dir=tmp_path, run=lambda cmd, check=True: None)


def test_drill_shell_command_round_trips(tmp_path) -> None:
    cmd = service.channel_shell_command(_drill(tmp_path, "compact", 150_000), "darwin")
    argv = shlex.split(cmd.split("/usr/bin/script -q /dev/null ", 1)[1])
    assert argv[argv.index("--autocompact") + 1] == "150000"


# --- the S6 orchestrator, with launchctl faked ------------------------------------------------------


class _FakeLaunchd:
    def __init__(self, agents: Path):
        self.agents, self.calls = agents, []

    def __call__(self, cmd, check=True):
        import subprocess as sp

        self.calls.append(cmd)
        out = ""
        if cmd[:2] == ["launchctl", "print"]:
            out = (self.agents / f"{service.DRILL_LABEL}.plist").read_text()
        return sp.CompletedProcess(cmd, 0, out, "")


def test_rollback_drill_passes_and_writes_the_log(tmp_path) -> None:
    from cimcime import drill

    agents = tmp_path / "agents"
    fake = _FakeLaunchd(agents)
    args = lambda: service.channel_shell_command(  # noqa: E731
        service.drill_spec(_spec(), tmp_path / "d", "compact", 150_000), "darwin")
    ok, log = drill.rollback_drill(tmp_path / "d", _spec(), run=fake, wait_turn=lambda w, s: True,
                                   process_args=args, agents_dir=agents, log_dir=tmp_path / "drills")
    text = log.read_text()
    assert ok, text
    assert "rollback render vs saved legacy render: byte-identical" in text
    assert "S6 PASS" in text
    assert list(agents.iterdir()) == []  # uninstalled
    assert all(service.CHANNEL_LABEL not in " ".join(c) for c in fake.calls)


def test_rollback_drill_fails_when_the_session_never_starts(tmp_path) -> None:
    from cimcime import drill

    agents = tmp_path / "agents"
    ok, log = drill.rollback_drill(tmp_path / "d", _spec(), run=_FakeLaunchd(agents), wait_turn=lambda w, s: False,
                                   process_args=lambda: "", agents_dir=agents, log_dir=tmp_path / "drills")
    assert not ok
    assert "[FAIL] legacy: session reached its first turn" in log.read_text()
    assert list(agents.iterdir()) == []


def test_first_turn_needs_a_new_session_not_a_touched_old_one(tmp_path) -> None:
    import os

    from cimcime import drill

    work = tmp_path / "work"
    d = tmp_path / "projects" / drill._slug(work)
    d.mkdir(parents=True)
    old = d / "old.jsonl"
    old.write_text('{"type":"user","timestamp":"2026-12-07T10:00:00Z"}\n{"type":"assistant","timestamp":"2026-12-07T10:00:01Z"}\n')
    since = 1_796_637_600.0 + 60  # 2026-12-07T10:01:00Z
    os.utime(old, (since + 5, since + 5))  # killed after `since`: touched
    assert not drill.first_turn_seen(work, since, projects=tmp_path / "projects")
    (d / "new.jsonl").write_text('{"type":"user","timestamp":"2026-12-07T10:02:00Z"}\n'
                                 '{"type":"assistant","timestamp":"2026-12-07T10:02:01Z"}\n')
    assert drill.first_turn_seen(work, since, projects=tmp_path / "projects")


# --- handoff --latest --hook (the SessionStart hook after a compaction) -------------------------------


def test_handoff_latest_hook_prints_additional_context_and_logs(monkeypatch, capsys) -> None:
    from cimcime import handoff, memory
    from cimcime.cli import _local_command

    monkeypatch.setattr(handoff, "latest_text", lambda *a, **k: "Brief: q#999 zebra item")
    assert _local_command(["handoff", "--latest", "--hook"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"] == {"hookEventName": "SessionStart", "additionalContext": "Brief: q#999 zebra item"}
    assert memory.hook_results()[-1]["event"] == "SessionStart"


def test_handoff_hook_never_fails(monkeypatch) -> None:
    from cimcime import handoff, memory
    from cimcime.cli import _local_command

    def boom(*a, **k):
        raise RuntimeError("db locked")

    monkeypatch.setattr(handoff, "latest_text", boom)
    assert _local_command(["handoff", "--latest", "--hook"]) == 0
    assert memory.hook_results()[-1]["ok"] is False
