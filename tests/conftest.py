import pytest


@pytest.fixture(autouse=True)
def _no_real_session_transcripts(monkeypatch, tmp_path_factory):
    """Rotation (ADR-0022) must never read the live session's transcripts or act on a real flag."""
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(tmp_path_factory.mktemp("no-transcripts")))
    monkeypatch.delenv("CIMCIME_ROTATION", raising=False)


@pytest.fixture(autouse=True)
def _no_real_session_unit(monkeypatch, tmp_path_factory):
    """The installed session unit of this machine must not decide which directory a test looks in."""
    from cimcime import rotation

    path = tmp_path_factory.mktemp("no-unit") / "com.cimcime.telegram-channel.plist"
    monkeypatch.setattr(rotation, "session_plist", lambda: path)


@pytest.fixture(autouse=True)
def _fixed_owner_settings(monkeypatch):
    """The config of the machine that runs the tests must not decide the language of a voice test."""
    monkeypatch.setenv("CIMCIME_OWNER_LANGUAGE", "tr")
    monkeypatch.setenv("CIMCIME_OWNER_TIMEZONE", "Europe/Istanbul")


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
def _no_real_service_shell(monkeypatch):
    """The live channel service must not decide a watchdog test."""
    from cimcime import startcheck

    monkeypatch.setattr(startcheck, "sessionless_shell", lambda: None)
    monkeypatch.setattr(startcheck, "session_age_s", lambda: None)
    monkeypatch.setattr(startcheck, "job", lambda: None, raising=False)


@pytest.fixture(autouse=True)
def _no_real_memory_db(monkeypatch, tmp_path_factory):
    """Tests must never write summaries or handoff briefs into the real memory database."""
    monkeypatch.setenv("CIMCIME_MEMORY_DB", str(tmp_path_factory.mktemp("memory") / "memory.db"))


@pytest.fixture(autouse=True)
def _no_real_message_log(monkeypatch, tmp_path_factory):
    """The continuity driver now feeds the memory index from the message log every pass: tests must
    never read the owner's real message log for that (or anything else that uses the default path)."""
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path_factory.mktemp("msglog") / "messages.db"))


@pytest.fixture(autouse=True)
def _no_real_hook_log(monkeypatch, tmp_path_factory):
    """Hook runs are logged to <state>/hooks.log; a test that runs a --hook command without its own
    CIMCIME_STATE_DIR must not write into the real state directory."""
    monkeypatch.setenv("CIMCIME_HOOK_LOG_DIR", str(tmp_path_factory.mktemp("hooklog")))


@pytest.fixture(autouse=True)
def _memory_mode_legacy(monkeypatch):
    """The real cimcime.toml may set `[memory] mode`; tests start from legacy."""
    monkeypatch.setenv("CIMCIME_MEMORY_MODE", "legacy")


@pytest.fixture(autouse=True)
def _worker_cap_off(monkeypatch):
    """The real cimcime.toml may turn the worker daily cap on (ADR-0023); tests start with it off."""
    monkeypatch.setenv("CIMCIME_WORKER_DAILY_CAP", "0")


@pytest.fixture(autouse=True)
def _no_real_pick_log(monkeypatch, tmp_path_factory):
    """`model-select` appends every pick to a log (worker meter); tests must not write the real one."""
    monkeypatch.setenv("CIMCIME_PICK_LOG", str(tmp_path_factory.mktemp("picks") / "model-picks.jsonl"))


@pytest.fixture(autouse=True)
def _no_real_job_log(monkeypatch, tmp_path_factory):
    """`status` and `jobs` sync the per-job log; tests must not write the real one or read the real budget."""
    monkeypatch.setenv("CIMCIME_JOB_LOG", str(tmp_path_factory.mktemp("jobs") / "jobs.db"))
    monkeypatch.setenv("CIMCIME_FABLE_JOB_BUDGET", "2500000")


@pytest.fixture(autouse=True)
def _no_real_usage_history(monkeypatch, tmp_path_factory):
    """Every usage verdict stores the reading it saw; tests must not write the real history."""
    monkeypatch.setenv("CIMCIME_USAGE_HISTORY", str(tmp_path_factory.mktemp("usage") / "usage-history.db"))


@pytest.fixture(autouse=True)
def _no_real_delegation_log(monkeypatch, tmp_path_factory):
    """`model-select` also records each pick in the delegation log (ADR-0012); tests must not write the real one."""
    monkeypatch.setenv("CIMCIME_DELEGATION_LOG", str(tmp_path_factory.mktemp("deleg") / "delegations.db"))


@pytest.fixture(autouse=True)
def _profile_isolated(monkeypatch, tmp_path_factory):
    """Model profiles: no env override and no real <data_dir>/profile.json; tests start from balanced."""
    from cimcime import config

    monkeypatch.delenv("CIMCIME_PROFILE", raising=False)
    path = tmp_path_factory.mktemp("profile") / "profile.json"
    monkeypatch.setattr(config, "profile_state_path", lambda: path)


@pytest.fixture(autouse=True)
def _no_real_channel_logs(monkeypatch, tmp_path_factory):
    """The live session's terminal output must not decide a test."""
    monkeypatch.setenv("CIMCIME_CHANNEL_LOG_DIR", str(tmp_path_factory.mktemp("channel-logs")))


@pytest.fixture(autouse=True)
def _no_real_background_work(monkeypatch):
    """Commands running under the live session must not decide a driver test."""
    from cimcime import background

    monkeypatch.setattr(background, "gather", lambda *a, **k: background.Evidence())
