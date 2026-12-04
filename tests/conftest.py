import pytest


@pytest.fixture(autouse=True)
def _no_real_claude_refresh(monkeypatch):
    """Tests must never spawn a real `claude -p` turn."""
    from cimcime import usage_guard

    monkeypatch.setattr(usage_guard, "_spawn_refresh", lambda: "")
