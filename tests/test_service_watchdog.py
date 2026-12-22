import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cimcime import service, watchdog


def _spec():
    return service.Spec(Path("/work"), "/bin/claude", "/bin/cimcime", "/bin:/usr/bin", Path("/logs"))


def test_launchd_plists_are_wellformed():
    import xml.dom.minidom as md

    md.parseString(service.render_launchd_channel(_spec()))
    md.parseString(service.render_launchd_watchdog(_spec()))


def test_channel_uses_pty_wrapper():
    assert "script -q /dev/null" in service.channel_shell_command(_spec(), "darwin")
    assert "script -qfec" in service.channel_shell_command(_spec(), "linux")


def test_systemd_units_reference_commands():
    assert "ExecStart=/bin/cimcime watchdog" in service.render_systemd_watchdog_service(_spec())
    assert "Restart=always" in service.render_systemd_channel(_spec())


def test_decide_once_per_message():
    assert watchdog.decide(5, "1", {}) == (False, False)
    assert watchdog.decide(10, "1", {}) == (True, False)
    assert watchdog.decide(25, "1", {"notified": "1"}, "idle") == (False, True)
    assert watchdog.decide(25, "1", {"notified": "1", "restarted": "1"}, "idle") == (False, False)


def test_oldest_unanswered(tmp_path):
    db = tmp_path / "m.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, direction TEXT, message_id TEXT, sent_at TEXT, text TEXT)")
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    def add(d, mins):
        c.execute("INSERT INTO messages (chat_id,direction,sent_at,text) VALUES ('7',?,?,'x')", (d, (now - timedelta(minutes=mins)).isoformat()))
    add("inbound", 50); add("outbound", 40); add("inbound", 15)
    c.commit(); c.close()
    un = watchdog.oldest_unanswered(db, now)
    assert un and un.chat_id == "7" and un.age_min == 15
    assert watchdog.oldest_unanswered(tmp_path / "none.db", now) is None


def test_busy_session_is_never_restarted():
    # the 2026-11-11 bug: 20+ min of silent work killed by the old hard fallback
    assert watchdog.decide(25, "k", {}, None) == (True, False)
    assert watchdog.decide(120, "k", {"notified": "k"}, None) == (False, False)


def test_restart_rules():
    assert watchdog.decide(4, "k", {}, "prompt") == (True, True)
    assert watchdog.decide(4, "k", {}, "idle") == (False, False)
    assert watchdog.decide(16, "k", {}, "idle") == (True, True)
    assert watchdog.decide(4, "k", {"notified": "k", "restarted": "k"}, "prompt") == (False, False)


def test_stuck_signal(tmp_path):
    import os
    f = tmp_path / "channel.out"
    f.write_text("Do you want to proceed?")
    now = datetime.now(timezone.utc)
    assert watchdog.stuck_signal(f, now) is None  # fresh output = busy
    old = now.timestamp() - 600
    os.utime(f, (old, old))
    assert watchdog.stuck_signal(f, now) == "prompt"
    f.write_text("working")
    os.utime(f, (old, old))
    assert watchdog.stuck_signal(f, now) == "idle"


def test_fresh_transcript_means_busy_even_if_terminal_silent(tmp_path):
    import os
    out = tmp_path / "channel.out"
    out.write_text("quiet")
    old = datetime.now(timezone.utc).timestamp() - 3600
    os.utime(out, (old, old))
    log = tmp_path / "s.jsonl"
    log.write_text("{}")  # just written
    assert watchdog.stuck_signal([out, log]) is None
    os.utime(log, (old, old))
    assert watchdog.stuck_signal([out, log]) == "idle"
    assert watchdog.stuck_signal([tmp_path / "missing"]) is None


def test_screen_prompt_alert_once_per_stall():
    assert watchdog.screen_prompt_alert("prompt", {}, "k1")
    assert not watchdog.screen_prompt_alert("prompt", {"screen_alert": "k1"}, "k1")
    assert not watchdog.screen_prompt_alert("idle", {}, "k1")
    assert not watchdog.screen_prompt_alert(None, {}, "k1")


def test_stuck_signal_recognises_spaceless_startup_dialog(tmp_path):
    """The 2026-11-24 outage: the Chrome-extension dialog, captured with its spaces stripped."""
    import os
    f = tmp_path / "channel.out"
    f.write_text("ClaudeinChromeextensiondetected\n❯No,keepbrowsertoolsoff\nEntertoconfirm·Esctokeepbrowsertoolsoff", encoding="utf-8")
    now = datetime.now(timezone.utc)
    old = now.timestamp() - 600
    os.utime(f, (old, old))
    assert watchdog.stuck_signal(f, now) == "prompt"


def test_service_down_alert_once_per_outage():
    assert not watchdog.service_down_alert("restart-failed", {}, "down")  # first miss: planned restart?
    assert watchdog.service_down_alert("restart-failed", {"down_seen": "down"}, "down")
    assert not watchdog.service_down_alert("restart-failed", {"down_seen": "down", "down_alert": "down"}, "down")
    assert not watchdog.service_down_alert("ok", {}, "down")
    assert not watchdog.service_down_alert("restarted", {}, "down")


def test_claude_args_model_flag_only_when_set():
    base = service.Spec(Path("/work"), "/bin/claude", "/bin/cimcime", "/bin:/usr/bin", Path("/logs"))
    assert "--model" not in base.claude_args()
    fable = service.Spec(Path("/work"), "/bin/claude", "/bin/cimcime", "/bin:/usr/bin", Path("/logs"), "fable")
    a = fable.claude_args()
    assert a[a.index("--model") + 1] == "fable"
    assert "--model" in service.channel_shell_command(fable, "darwin")


def test_fresh_session_gets_a_startup_prompt_as_last_argument():
    # A headless session takes no turn until something prompts it: without an initial prompt
    # every restart (boot, deploy, continuity nudge, watchdog) left an idle session that never
    # ran the startup protocol (2026-12-04: 25 nudges, zero self-started sessions).
    for spec in (_spec(), service.Spec(Path("/work"), "/bin/claude", "/bin/cimcime", "/bin", Path("/logs"), "fable")):
        args = spec.claude_args()
        assert args[-1] == service.STARTUP_PROMPT
        assert not args[-2].startswith("--channels")  # never directly after a flag that could swallow it
    assert "unanswered-messages" in service.STARTUP_PROMPT and "queue next" in service.STARTUP_PROMPT
    assert "'" not in service.STARTUP_PROMPT  # the shell template in scripts/ single-quotes it


def test_launchd_template_passes_the_same_startup_prompt():
    template = (Path(__file__).parent.parent / "scripts" / "com.cimcime.telegram-channel.plist").read_text(encoding="utf-8")
    assert f"'{service.STARTUP_PROMPT}'; rc=$?; /usr/bin/pkill -P $$ -x tail; exit $rc; }}</string>" in template


def test_main_session_model_is_pinned_in_template_and_default_spec(monkeypatch):
    """A reinstall must not drop the model: the hand-edited plist lost it on 2026-12-05."""
    template = (Path(__file__).parent.parent / "scripts" / "com.cimcime.telegram-channel.plist").read_text(encoding="utf-8")
    assert service.DEFAULT_MODEL == "opus"
    assert f" --model {service.DEFAULT_MODEL} " in template
    spec = service.Spec(Path("/work"), "/bin/claude", "/bin/cimcime", "/bin", Path("/logs"), service.DEFAULT_MODEL)
    args = spec.claude_args()
    assert args[args.index("--model") + 1] == "opus" and args[-1] == service.STARTUP_PROMPT
