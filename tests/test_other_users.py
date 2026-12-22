"""Cimcime on a computer that is not the author's: logged out, no data yet, another owner, another language."""
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from cimcime import cli, config, state_store
from cimcime.workqueue import parse_when


def _main(monkeypatch, capsys, *argv):
    """(exit code, stdout, stderr) of the real entry point."""
    monkeypatch.setattr(sys, "argv", ["cimcime", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    out = capsys.readouterr()
    return exc.value.code, out.out, out.err


def _gh(monkeypatch, error):
    def run(cmd, **kwargs):
        raise error(cmd)

    monkeypatch.setenv("CIMCIME_REPO", "someone/state")
    monkeypatch.setattr(state_store.subprocess, "run", run)


def _failed(rc, stderr):
    return lambda cmd: subprocess.CalledProcessError(rc, cmd, output="", stderr=stderr)


# -- gh logged out, missing or refused -------------------------------------------------------------------

@pytest.mark.parametrize("error, says", [
    (_failed(4, "To get started with GitHub CLI, please run:  gh auth login\n"), "gh auth login"),
    (_failed(1, "HTTP 401: Bad credentials (https://api.github.com/graphql)\n"), "gh auth login"),
    (_failed(1, "GraphQL: Could not resolve to a Repository with the name 'someone/state'. (repository)\n"), "someone/state"),
    (_failed(1, "error connecting to api.github.com\n"), "error connecting to api.github.com"),
    (lambda cmd: FileNotFoundError(2, "No such file or directory", "gh"), "cli.github.com"),
])
def test_store_command_says_what_to_do_when_gh_fails(monkeypatch, capsys, error, says):
    _gh(monkeypatch, error)
    code, out, err = _main(monkeypatch, capsys, "get-phase")
    assert code == 1 and out == ""
    assert says in err and "Traceback" not in err


def test_store_command_without_a_repo_says_what_to_do(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("CIMCIME_REPO", raising=False)
    monkeypatch.setattr("cimcime.config.config_paths", lambda: [])
    monkeypatch.chdir(tmp_path)  # no git remote here
    code, out, err = _main(monkeypatch, capsys, "get-phase")
    assert code == 1 and out == "" and "cimcime init" in err


def test_another_missing_file_is_not_blamed_on_gh(monkeypatch):
    _gh(monkeypatch, lambda cmd: FileNotFoundError(2, "No such file or directory", "/some/other/file"))
    monkeypatch.setattr(sys, "argv", ["cimcime", "get-phase"])
    with pytest.raises(FileNotFoundError):
        cli.main()


# -- ci-audit looks at the configured owner's repos ------------------------------------------------------

def _gh_listing(seen):
    def runner(cmd, *a, **k):
        seen.append(cmd)
        return (0, "someone/a\nbarisdemirkap/b\n", "") if "user/repos" in " ".join(cmd) else (1, "", "404 Not Found")
    return runner


def test_ci_audit_uses_the_configured_owner(monkeypatch, capsys):
    from cimcime import ci_audit

    monkeypatch.setenv("CIMCIME_REPO", "someone/state")
    seen = []
    assert ci_audit.run([], _gh_listing(seen)) == 0
    assert json.loads(capsys.readouterr().out)["repos"] == 1
    assert any("repos/someone/a/" in part for cmd in seen for part in cmd)
    assert not any("barisdemirkap" in part for cmd in seen for part in cmd)


def test_ci_audit_without_an_owner_says_so(monkeypatch, capsys, tmp_path):
    from cimcime import ci_audit

    monkeypatch.delenv("CIMCIME_REPO", raising=False)
    monkeypatch.setattr("cimcime.config.config_paths", lambda: [])
    monkeypatch.chdir(tmp_path)
    seen = []
    assert ci_audit.run([], _gh_listing(seen)) == 3 and not seen
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and "--owner" in out["error"]
    assert ci_audit.run(["--repo", "o/r"], _gh_listing(seen)) == 0  # named repos need no owner


# -- the owner's language and time zone ------------------------------------------------------------------

ISTANBUL_2130 = datetime(2026, 7, 1, 18, 30, tzinfo=timezone.utc).timestamp()  # 21:30 in Istanbul
NOON = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def settings(monkeypatch, tmp_path):
    """Writes the one config file there is; without a call there is none."""
    for name in ("CIMCIME_REPO", "CIMCIME_OWNER_LANGUAGE", "CIMCIME_OWNER_TIMEZONE"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "cimcime.toml"
    monkeypatch.setattr(config, "config_paths", lambda: [path])
    return path.write_text


@pytest.fixture
def new_york(monkeypatch):
    """The computer's own clock is set to New York."""
    if not hasattr(time, "tzset"):
        pytest.skip("no tzset")
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("text", ["[memory]\nmode = 'compact'\n", "repo = 'barisdemirkap/forward-deployed-engineer'\n"])
def test_the_first_install_keeps_turkish_and_istanbul_without_a_new_setting(settings, new_york, text):
    settings(text)
    assert config.owner_language() == ("tr", None)
    assert config.owner_timezone()[1:] == ("Europe/Istanbul", None)
    assert parse_when("21:30 local", now=NOON) == parse_when("21:30 TR", now=NOON) == ISTANBUL_2130


@pytest.mark.parametrize("text", [None, "repo = 'someone/state'\n"])
def test_a_new_install_follows_the_owner_and_the_computer(settings, new_york, text):
    if text:
        settings(text)
    assert config.owner_language() == ("auto", None)
    assert config.owner_timezone() == (None, "local", None)
    assert parse_when("21:30 local", now=NOON) == datetime(2026, 7, 2, 1, 30, tzinfo=timezone.utc).timestamp()
    assert parse_when("21:30 TR", now=NOON) == ISTANBUL_2130  # an explicit zone means the same everywhere


def test_settings_from_the_config_and_the_environment(settings, monkeypatch):
    settings("[owner]\nlanguage = 'DE'\ntimezone = 'Europe/Berlin'\n")
    assert config.owner_language() == ("de", None)
    assert config.owner_timezone()[1] == "Europe/Berlin"
    assert parse_when("21:30 local", now=NOON) == datetime(2026, 7, 1, 19, 30, tzinfo=timezone.utc).timestamp()
    monkeypatch.setenv("CIMCIME_OWNER_LANGUAGE", "en")
    monkeypatch.setenv("CIMCIME_OWNER_TIMEZONE", "UTC")
    assert config.owner_language() == ("en", None) and config.owner_timezone()[1] == "UTC"


@pytest.mark.parametrize("text", ["[owner]\nlanguage = 5\ntimezone = 'Mars/Base'\n", "owner = 3\n", "[owner\n"])
def test_a_bad_setting_warns_and_never_invents_a_time(settings, text):
    settings(text)
    language, warning = config.owner_language()
    assert language == "auto" and warning
    assert config.owner_timezone()[2]
    with pytest.raises(ValueError, match="time zone|config"):
        parse_when("21:30 local", now=NOON)


def test_istanbul_needs_no_tz_database(settings, monkeypatch):
    """Windows has none."""
    import zoneinfo

    def missing(key):
        raise zoneinfo.ZoneInfoNotFoundError(key)

    monkeypatch.setattr(zoneinfo, "ZoneInfo", missing)
    settings("[owner]\ntimezone = 'Europe/Istanbul'\n")
    assert parse_when("21:30 local", now=NOON) == ISTANBUL_2130


def test_init_writes_the_settings_of_a_new_install(settings, monkeypatch, tmp_path):
    from cimcime import init_cmd

    monkeypatch.chdir(tmp_path)
    init_cmd.write_config("barisdemirkap/another-one", local=True)  # even with this owner: init is a new install
    assert config.get_repo() == "barisdemirkap/another-one"
    assert config.owner_language() == ("auto", None) and config.owner_timezone() == (None, "local", None)


def test_the_agent_can_read_the_settings(settings, monkeypatch, capsys):
    from cimcime import session_start

    settings("[owner]\nlanguage = 'de'\ntimezone = 'Europe/Berlin'\n")
    code, out, _ = _main(monkeypatch, capsys, "owner-settings")
    seen = json.loads(out)
    assert code == 0 and seen["language"] == "de" and seen["time_zone"] == "Europe/Berlin" and seen["now"]
    text = session_start.render({**session_start.gather("7")[0]})
    assert "== owner settings: language de, time zone Europe/Berlin" in text


def test_the_agent_prompt_names_no_fixed_language():
    text = (Path(__file__).resolve().parents[1] / ".claude" / "agents" / "cimcime.md").read_text(encoding="utf-8")
    assert "The owner writes Turkish" not in text and "owner-settings" in text


# -- voice in the owner's language -----------------------------------------------------------------------

@pytest.fixture
def engines(monkeypatch, tmp_path):
    from cimcime import voice

    calls = []

    def engine(name):
        def run(text, *args, **kwargs):
            calls.append((name, text, args[0] if name == "edge" else None))
            return name
        return run

    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.delenv(voice.TTS_VOICE_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", tmp_path / "none")
    monkeypatch.setattr(voice, "_find_tool", lambda name, fallback=None: name)
    monkeypatch.setattr(voice, "_run", lambda cmd, timeout: calls.append(("run", cmd, None)))
    monkeypatch.setattr(voice, "_synthesize_turkish", engine("tr"))
    monkeypatch.setattr(voice, "_synthesize_english", engine("en"))
    monkeypatch.setattr(voice, "_synthesize_edge_natural", engine("edge"))
    return calls


@pytest.mark.parametrize("language, text, engine", [
    ("tr", "Hello there", "tr"), ("en", "Hello there", "en"), ("auto", "Hello there", "en"),
    ("auto", "Bugün hava çok güzel, dışarı çıkalım", "tr"),
])
def test_voice_reply_uses_the_owner_language(engines, monkeypatch, tmp_path, language, text, engine):
    from cimcime import voice

    monkeypatch.setenv("CIMCIME_OWNER_LANGUAGE", language)
    assert voice.synthesize(text, tmp_path / "o.ogg") == engine


def test_voice_reply_in_another_language_needs_a_voice(engines, monkeypatch, tmp_path):
    from cimcime import voice

    monkeypatch.setenv("CIMCIME_OWNER_LANGUAGE", "de")
    with pytest.raises(voice.VoiceError, match="CIMCIME_TTS_VOICE"):
        voice.synthesize("Guten Tag", tmp_path / "o.ogg")
    monkeypatch.setenv("CIMCIME_TTS_VOICE", "de-DE-KatjaNeural")
    assert voice.synthesize("Guten Tag", tmp_path / "o.ogg") == "edge"
    assert engines[0] == ("edge", "Guten Tag", "de-DE-KatjaNeural")


@pytest.mark.parametrize("language", ["tr", "de", "auto"])
def test_transcription_uses_the_owner_language(engines, monkeypatch, tmp_path, language):
    from cimcime import voice

    monkeypatch.setenv("CIMCIME_OWNER_LANGUAGE", language)
    audio = tmp_path / "a.ogg"
    audio.write_bytes(b"0")
    monkeypatch.setenv(voice.MODEL_ENV, str(audio))
    monkeypatch.setattr(voice, "audio_duration_seconds", lambda p: 1.0)
    monkeypatch.setattr(voice, "_run", lambda cmd, timeout: engines.append(cmd) or SimpleNamespace(stdout="hi"))
    assert voice.transcribe(audio) == "hi"
    assert engines[-1][engines[-1].index("-l") + 1] == language


# -- usage readings on a computer that has none ----------------------------------------------------------

def _usage(tmp_path, **files):
    from cimcime import usage_guard

    for name, text in files.items():
        (tmp_path / f"{name.replace('_', '-')}.json").write_text(text if isinstance(text, str) else json.dumps(text))
    return usage_guard.check(tmp_path, NOON)


def _statusline(five=10, seven=20, at=NOON - 60):
    return {"captured_at": at, "data": {"rate_limits": {"five_hour": {"used_percentage": five},
                                                        "seven_day": {"used_percentage": seven}}}}


def test_no_usage_reading_is_unknown_with_a_next_step(monkeypatch, capsys, tmp_path):
    from cimcime import usage_guard

    monkeypatch.setattr(usage_guard.check, "__defaults__", (tmp_path / "never-created", None))
    code, out, err = _main(monkeypatch, capsys, "usage-check")
    seen = json.loads(out)
    assert code == 0 and seen["verdict"] == "unknown" and seen["learning_allowed"] is False
    assert "/usage" in seen["next_step"] and "cimcime service install" in seen["next_step"]
    assert not {"five_hour", "seven_day", "last_seen", "age_s"} & set(seen)


@pytest.mark.parametrize("files", [
    {"statusline": ""}, {"statusline": "null"}, {"statusline": []}, {"statusline": {"captured_at": NOON, "data": {}}},
    {"statusline": {"captured_at": NOON, "data": {"rate_limits": None}}},  # an API key has no limits
    {"statusline": _statusline(five=None)}, {"statusline": _statusline(seven="20")}, {"statusline": _statusline(five=True)},
    {"statusline": _statusline(at="soon")}, {"statusline": _statusline(at=None)},
    {"statusline": '{"captured_at": Infinity, "data": {"rate_limits": {"five_hour": {"used_percentage": 1}, "seven_day": {"used_percentage": 1}}}}'},
    {"statusline": '{"captured_at": %d, "data": {"rate_limits": {"five_hour": {"used_percentage": NaN}, "seven_day": {"used_percentage": 1}}}}' % NOON},
    {"usage": {"checked_at": NOON, "percent": {"five_hour": None, "seven_day": None}}}, {"usage": 3},
    {"usage_probe": {"checked_at": NOON, "five_hour": None, "seven_day": 3}}, {"usage_probe": "{"},
])
def test_an_incomplete_usage_reading_is_no_reading(tmp_path, files):
    seen = _usage(tmp_path, **files)
    assert seen["verdict"] == "unknown" and seen["next_step"]
    assert not {"five_hour", "seven_day", "last_seen", "age_s"} & set(seen)


def test_an_incomplete_reading_does_not_hide_a_good_one(tmp_path):
    seen = _usage(tmp_path, statusline=_statusline(five=None, at=NOON),
                  usage_probe={"checked_at": NOON - 60, "five_hour": 11, "seven_day": 22})
    assert (seen["verdict"], seen["source"], seen["seven_day"]) == ("normal", "probe", 22)
