import pytest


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
