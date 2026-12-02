import json
from pathlib import Path

import pytest

from cimcime import voice


def test_kill_switch_env_disables_everything(monkeypatch, tmp_path):
    monkeypatch.setenv(voice.VOICE_DISABLED_ENV, "off")
    with pytest.raises(voice.VoiceError, match="switched off"):
        voice.transcribe(tmp_path / "x.ogg")
    with pytest.raises(voice.VoiceError, match="switched off"):
        voice.synthesize("merhaba", tmp_path / "x.ogg")


def test_kill_switch_file_disables(monkeypatch, tmp_path):
    flag = tmp_path / "voice.off"
    flag.write_text("")
    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", flag)
    assert not voice.is_enabled()


def test_transcribe_rejects_oversize_file(monkeypatch, tmp_path):
    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", tmp_path / "none")
    big = tmp_path / "big.ogg"
    big.write_bytes(b"0")
    monkeypatch.setattr(voice, "MAX_AUDIO_BYTES", 0)
    with pytest.raises(voice.VoiceError, match="too large"):
        voice.transcribe(big)


def test_transcribe_rejects_long_audio(monkeypatch, tmp_path):
    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", tmp_path / "none")
    f = tmp_path / "a.ogg"
    f.write_bytes(b"0")
    monkeypatch.setattr(voice, "audio_duration_seconds", lambda p: 999.0)
    with pytest.raises(voice.VoiceError, match="longer than"):
        voice.transcribe(f)


def test_synthesize_rejects_long_text(monkeypatch, tmp_path):
    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", tmp_path / "none")
    with pytest.raises(voice.VoiceError, match="too long"):
        voice.synthesize("a" * (voice.MAX_TTS_CHARS + 1), tmp_path / "o.ogg")


def test_synthesize_falls_back_to_local_voice_when_edge_fails(monkeypatch, tmp_path):
    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", tmp_path / "none")
    monkeypatch.setattr(voice, "_find_tool", lambda name, fallback=None: name)
    monkeypatch.setattr(voice, "YAZGI_PY", tmp_path / "missing-yazgi-python")

    def boom(*a, **k):
        raise voice.VoiceError("offline")

    calls = []
    monkeypatch.setattr(voice, "_synthesize_edge", boom)
    monkeypatch.setattr(voice, "_synthesize_local", lambda t, p: calls.append("local"))
    monkeypatch.setattr(voice, "_run", lambda cmd, timeout: calls.append(cmd[0]))
    assert voice.synthesize("merhaba", tmp_path / "o.ogg") == "macos-say"
    assert calls[0] == "local"


def test_bot_token_never_appears_in_network_error(monkeypatch, tmp_path):
    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", tmp_path / "none")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "SECRET123")
    import urllib.error

    def fail(*a, **k):
        raise urllib.error.URLError("https://api.telegram.org/botSECRET123/sendVoice")

    monkeypatch.setattr(voice.urllib.request, "urlopen", fail)
    ogg = tmp_path / "r.ogg"
    ogg.write_bytes(b"x")
    with pytest.raises(voice.VoiceError) as err:
        voice.send_voice("1", ogg)
    assert "SECRET123" not in str(err.value)


def test_cli_voice_reports_failure_as_json(monkeypatch, capsys):
    monkeypatch.setenv(voice.VOICE_DISABLED_ENV, "off")
    from cimcime.cli import _local_command

    assert _local_command(["voice", "transcribe", "/nope.ogg"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_synthesize_uses_yazgi_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.delenv(voice.TTS_ENGINE_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", tmp_path / "none")
    monkeypatch.setattr(voice, "_find_tool", lambda name, fallback=None: name)
    py = tmp_path / "python"
    py.write_text("")
    monkeypatch.setattr(voice, "YAZGI_PY", py)
    calls = []
    monkeypatch.setattr(voice, "_run", lambda cmd, timeout: calls.append(cmd))
    assert voice.synthesize("merhaba", tmp_path / "o.ogg") == "yazgi"
    assert calls[0][0] == str(py)
    assert "atempo=1.15" in calls[1]


def _setup_engines(monkeypatch, tmp_path, cb=True, yz=True):
    monkeypatch.delenv(voice.VOICE_DISABLED_ENV, raising=False)
    monkeypatch.delenv(voice.CHATTERBOX_TEMPO_ENV, raising=False)
    monkeypatch.setattr(voice, "VOICE_DISABLED_FLAG", tmp_path / "none")
    monkeypatch.setattr(voice, "_find_tool", lambda name, fallback=None: name)
    cb_py, ref, yz_py = tmp_path / "cbpy", tmp_path / "ref.wav", tmp_path / "yzpy"
    for f in (cb_py, ref, yz_py):
        f.write_text("")
    monkeypatch.setattr(voice, "CHATTERBOX_PY", cb_py if cb else tmp_path / "nope")
    monkeypatch.setattr(voice, "CHATTERBOX_REF", ref)
    monkeypatch.setattr(voice, "YAZGI_PY", yz_py if yz else tmp_path / "nope2")
    return cb_py, ref, yz_py


def test_synthesize_chatterbox_when_selected(monkeypatch, tmp_path):
    cb_py, ref, _ = _setup_engines(monkeypatch, tmp_path)
    monkeypatch.setenv(voice.TTS_ENGINE_ENV, "chatterbox")
    calls = []
    monkeypatch.setattr(voice, "_run", lambda cmd, timeout: calls.append(cmd))
    assert voice.synthesize("merhaba", tmp_path / "o.ogg") == "chatterbox"
    assert calls[0][0] == str(cb_py) and calls[0][1] == "-I" and calls[0][-1] == str(ref)
    assert "atempo=1.20" in calls[1]


def test_chatterbox_tempo_env(monkeypatch, tmp_path):
    _setup_engines(monkeypatch, tmp_path)
    monkeypatch.setenv(voice.TTS_ENGINE_ENV, "chatterbox")
    monkeypatch.setenv(voice.CHATTERBOX_TEMPO_ENV, "1.1")
    calls = []
    monkeypatch.setattr(voice, "_run", lambda cmd, timeout: calls.append(cmd))
    voice.synthesize("merhaba", tmp_path / "o.ogg")
    assert "atempo=1.1" in calls[1]


def test_chatterbox_failure_falls_back_to_yazgi(monkeypatch, tmp_path):
    _, _, yz_py = _setup_engines(monkeypatch, tmp_path)
    monkeypatch.setenv(voice.TTS_ENGINE_ENV, "chatterbox")
    calls = []

    def run(cmd, timeout):
        calls.append(cmd)
        if cmd[0] != str(yz_py) and len(calls) == 1:
            raise voice.VoiceError("boom")

    monkeypatch.setattr(voice, "_run", run)
    assert voice.synthesize("merhaba", tmp_path / "o.ogg") == "yazgi"


def test_chatterbox_missing_ref_falls_back_to_yazgi(monkeypatch, tmp_path):
    _setup_engines(monkeypatch, tmp_path)
    monkeypatch.setattr(voice, "CHATTERBOX_REF", tmp_path / "missing.wav")
    monkeypatch.setenv(voice.TTS_ENGINE_ENV, "chatterbox")
    monkeypatch.setattr(voice, "_run", lambda cmd, timeout: None)
    assert voice.synthesize("merhaba", tmp_path / "o.ogg") == "yazgi"


def test_chatterbox_and_yazgi_failing_reach_macos(monkeypatch, tmp_path):
    _setup_engines(monkeypatch, tmp_path, cb=False, yz=False)
    monkeypatch.setenv(voice.TTS_ENGINE_ENV, "chatterbox")

    def boom(*a, **k):
        raise voice.VoiceError("offline")

    monkeypatch.setattr(voice, "_synthesize_edge", boom)
    monkeypatch.setattr(voice, "_synthesize_local", lambda t, p: None)
    monkeypatch.setattr(voice, "_run", lambda cmd, timeout: None)
    assert voice.synthesize("merhaba", tmp_path / "o.ogg") == "macos-say"
