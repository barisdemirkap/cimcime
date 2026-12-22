"""Memory plan step 1 (mode compact) go-live: the live channel unit is rendered by
scripts/install_telegram_launchd.sh from scripts/com.cimcime.telegram-channel.plist on every deploy, so the
template carries the memory mode; doctor checks that the installed unit runs the configured mode."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from cimcime import cli, doctor, service

ROOT = Path(__file__).parent.parent
TEMPLATE = ROOT / "scripts" / "com.cimcime.telegram-channel.plist"
INSTALLER = ROOT / "scripts" / "install_telegram_launchd.sh"
CIM = "/repo/.venv/bin/cimcime"
# The command line of the template before memory modes (origin/main 2864f39), as the installer rendered it.
LEGACY_SETTINGS = """--settings '{"enabledPlugins":{"telegram@claude-plugins-official":true}}' --channels"""
LEGACY_TAIL = "plain text output is never delivered.' 'Session start."


def _render(settings: str, extra: str) -> str:
    """What the installer's sed does with the two memory placeholders."""
    text = TEMPLATE.read_text(encoding="utf-8")
    return text.replace("SETTINGS_JSON", settings).replace("MEMORY_ARGS", f" {extra}" if extra else "")


def _config(tmp_path, monkeypatch, body: str) -> None:
    p = tmp_path / "cimcime.toml"
    p.write_text(body, encoding="utf-8")
    monkeypatch.setenv("CIMCIME_CONFIG", str(p))
    monkeypatch.delenv("CIMCIME_MEMORY_MODE", raising=False)


def test_legacy_flags_render_the_unit_as_before_memory_modes():
    settings, extra = service.channel_memory_flags(CIM, mode="legacy", hard_tokens=0)
    assert (settings, extra) == (service.CHANNEL_SETTINGS, "")
    text = _render(settings, extra)
    assert LEGACY_SETTINGS in text and LEGACY_TAIL in text
    assert "--autocompact" not in text and "SETTINGS_JSON" not in text and "MEMORY_ARGS" not in text
    assert doctor.installed_prompt_check(TEMPLATE).ok


def test_compact_flags_carry_the_three_hooks_and_autocompact():
    settings, extra = service.channel_memory_flags(CIM, mode="compact", hard_tokens=190_000)
    assert extra == "--autocompact 190000"
    data = json.loads(settings)
    assert data["enabledPlugins"] == {service.TELEGRAM_PLUGIN: True}
    assert data["hooks"]["PreCompact"][0]["hooks"][0]["command"] == f"{CIM} memory-snapshot --hook"
    assert data["hooks"]["PostCompact"][0]["hooks"][0]["command"] == f"{CIM} memory-compact --hook"
    start = data["hooks"]["SessionStart"][0]
    assert start["matcher"] == "compact" and start["hooks"][0]["command"] == f"{CIM} handoff --latest --hook"
    text = _render(settings, extra)
    assert "delivered.' --autocompact 190000 'Session start." in text
    assert f"--settings '{settings}' --channels" in text
    assert f"'{service.STARTUP_PROMPT}'; rc=$?; /usr/bin/pkill -P $$ -x tail; exit $rc; }}</string>" in text  # the prompt stays the last argument
    # same flags as `cimcime service install` renders for the channel unit
    spec = service.Spec(Path("/w"), "/bin/claude", CIM, "/bin", Path("/l"), memory_mode="compact", hard_tokens=190_000)
    assert spec.settings() == settings and spec.claude_args()[-3:-1] == ["--autocompact", "190000"]


def test_compact_flags_refuse_a_hard_tokens_claude_rejects():
    with pytest.raises(service.ServiceError, match="hard_tokens >= 100000"):
        service.channel_memory_flags(CIM, mode="compact", hard_tokens=0)


@pytest.mark.parametrize("bad", ["/it's/cimcime", "/a#b/cimcime", "/a&b/cimcime"])
def test_compact_flags_refuse_a_path_the_installer_cannot_paste(bad):
    with pytest.raises(service.ServiceError, match="cannot go into"):
        service.channel_memory_flags(bad, mode="compact", hard_tokens=190_000)


def test_cli_memory_flags_reads_cimcime_toml(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch, '[memory]\nmode = "compact"\nhard_tokens = 190000\n')
    assert cli._local_command(["service", "memory-flags", "--cimcime", CIM]) == 0
    settings, extra = capsys.readouterr().out.rstrip("\n").split("\t")
    assert extra == "--autocompact 190000" and "handoff --latest --hook" in settings

    _config(tmp_path, monkeypatch, "")
    assert cli._local_command(["service", "memory-flags", "--cimcime", CIM]) == 0
    assert capsys.readouterr().out == f"{service.CHANNEL_SETTINGS}\t\n"

    _config(tmp_path, monkeypatch, '[memory]\nmode = "compact"\n')
    assert cli._local_command(["service", "memory-flags", "--cimcime", CIM]) == 1
    assert "hard_tokens" in capsys.readouterr().err


@pytest.mark.skipif(shutil.which("zsh") is None, reason="the installer is a zsh script")
@pytest.mark.parametrize("line,args", [(f"{service.CHANNEL_SETTINGS}\t", ""),
                                       ('{"a":1}\t--autocompact 190000', "--autocompact 190000")])
def test_installer_splits_the_flags_line_like_python(line, args):
    out = subprocess.run(["zsh", "-c", "IFS=$'\\t' read -r S A <<< \"$1\"; print -r -- \"$S|$A|${A:+ $A}\"", "_", line],
                         capture_output=True, text=True, check=True).stdout.rstrip("\n")
    settings = line.split("\t")[0]
    assert out == f"{settings}|{args}|{(' ' + args) if args else ''}"


def test_installer_reads_memory_flags_before_touching_the_unit():
    template = TEMPLATE.read_text(encoding="utf-8")
    assert template.count("SETTINGS_JSON") == 1 and template.count("MEMORY_ARGS") == 1  # not in a comment
    text = INSTALLER.read_text(encoding="utf-8")
    assert "service memory-flags --cimcime" in text
    assert text.index("service memory-flags") < text.index('> "$DEST.new"') < text.index('launchctl load "$DEST"')
    assert '-e "s#SETTINGS_JSON#$SETTINGS_JSON#g"' in text and "s#MEMORY_ARGS#${MEMORY_ARGS:+ $MEMORY_ARGS}#g" in text


def _plist(tmp_path, settings: str, extra: str) -> Path:
    p = tmp_path / "com.cimcime.telegram-channel.plist"
    p.write_text(_render(settings, extra), encoding="utf-8")
    return p


def test_doctor_installed_memory_mode_compact(tmp_path):
    live = _plist(tmp_path, *service.channel_memory_flags(CIM, mode="compact", hard_tokens=190_000))
    ok = doctor.installed_memory_mode_check(live, mode="compact", hard_tokens=190_000)
    assert ok.ok and ok.required and "--autocompact 190000" in ok.detail
    stale = doctor.installed_memory_mode_check(live, mode="compact", hard_tokens=250_000)
    assert not stale.ok and stale.required and "--autocompact 190000 (config 250000)" in stale.detail
    legacy_unit = _plist(tmp_path, service.CHANNEL_SETTINGS, "")
    off = doctor.installed_memory_mode_check(legacy_unit, mode="compact", hard_tokens=190_000)
    assert not off.ok and off.required and "missing" in off.detail and "install_telegram_launchd.sh" in off.detail


def test_doctor_installed_memory_mode_legacy(tmp_path):
    legacy_unit = _plist(tmp_path, service.CHANNEL_SETTINGS, "")
    assert doctor.installed_memory_mode_check(legacy_unit, mode="legacy", hard_tokens=0).ok
    compact_unit = _plist(tmp_path, *service.channel_memory_flags(CIM, mode="compact", hard_tokens=190_000))
    left = doctor.installed_memory_mode_check(compact_unit, mode="legacy", hard_tokens=0)
    assert not left.ok and not left.required and "still runs compact" in left.detail
    assert doctor.installed_memory_mode_check(tmp_path / "missing.plist", mode="legacy") is None


def test_doctor_reads_the_service_install_render_too(tmp_path):
    spec = service.Spec(Path("/w"), "/bin/claude", CIM, "/bin", Path("/l"), memory_mode="compact", hard_tokens=190_000)
    p = tmp_path / "unit.plist"
    p.write_text(service.render_launchd_channel(spec), encoding="utf-8")
    assert doctor.installed_memory_mode_check(p, mode="compact", hard_tokens=190_000).ok


def test_doctor_run_checks_includes_the_installed_memory_mode_line(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor, "INSTALLED_CHANNEL_PLIST", _plist(tmp_path, service.CHANNEL_SETTINGS, ""))
    assert "installed memory mode" in [c.name for c in doctor.run_checks()]
