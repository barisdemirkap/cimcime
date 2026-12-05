import pytest


@pytest.fixture(autouse=True)
def _no_real_session_transcripts(monkeypatch, tmp_path_factory):
    """Rotation (ADR-0022) must never read the live session's transcripts or act on a real flag."""
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(tmp_path_factory.mktemp("no-transcripts")))
    monkeypatch.delenv("CIMCIME_ROTATION", raising=False)


@pytest.fixture(autouse=True)
def _no_real_claude_refresh(monkeypatch):
    """Tests must never spawn a real `claude -p` turn."""
    from cimcime import usage_guard

    monkeypatch.setattr(usage_guard, "_spawn_refresh", lambda: "")


@pytest.fixture(autouse=True)
def _no_real_telegram(monkeypatch):
    """Tests must never read the real bot token or reach the Telegram API; tests that exercise the
    sender patch watchdog.read_token / owner_chat_id / send_alert themselves."""
    from cimcime import watchdog

    def forbidden(*args, **kwargs):
        raise AssertionError("test tried to send a real Telegram message")

    monkeypatch.setattr(watchdog, "read_token", lambda: None)
    monkeypatch.setattr(watchdog, "send_alert", forbidden)
    monkeypatch.setattr(watchdog, "api_ok", lambda token: False)


@pytest.fixture(autouse=True)
def _no_real_memory_db(monkeypatch, tmp_path_factory):
    """Tests must never write summaries or handoff briefs into the real memory database."""
    monkeypatch.setenv("CIMCIME_MEMORY_DB", str(tmp_path_factory.mktemp("memory") / "memory.db"))


@pytest.fixture(autouse=True)
def _worker_cap_off(monkeypatch):
    """The real cimcime.toml may turn the worker daily cap on (ADR-0023); tests start with it off."""
    monkeypatch.setenv("CIMCIME_WORKER_DAILY_CAP", "0")
