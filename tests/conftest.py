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
