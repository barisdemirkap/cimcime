import io
import json
import os
import subprocess
import sys
from pathlib import Path

from cimcime.message_log import Direction, MessageLog
from cimcime.telegram_reply_hook import REPLY_TOOL, main, message_id_of

SCRIPT = Path(__file__).resolve().parent.parent / "src" / "cimcime" / "telegram_reply_hook.py"


def _payload(tool=REPLY_TOOL, text="hello", response=None):
    return {
        "tool_name": tool,
        "tool_input": {"chat_id": "42", "text": text},
        "tool_response": response if response is not None else [{"type": "text", "text": "sent (id: 777)"}],
    }


def _run(payload, monkeypatch, tmp_path):
    db = tmp_path / "m.db"
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(db))
    code = main(io.StringIO(json.dumps(payload)))
    return code, MessageLog(db).recent("42")


def test_message_id_parsing():
    assert message_id_of([{"type": "text", "text": "sent (id: 12)"}]) == "12"
    assert message_id_of("sent (id: 5)") == "5"
    assert message_id_of({"content": "nothing"}) is None


def test_message_id_of_multipart_send_takes_first_part():
    assert message_id_of("sent 2 parts (ids: 2957, 2958)") == "2957"
    assert message_id_of([{"type": "text", "text": "sent 3 parts (ids: 10, 11, 12)"}]) == "10"


def test_logs_outbound_reply(monkeypatch, tmp_path):
    code, rows = _run(_payload(), monkeypatch, tmp_path)
    assert code == 0
    assert [(r.direction, r.message_id, r.text) for r in rows] == [(Direction.OUTBOUND, "777", "hello")]


def test_duplicate_run_keeps_one_row(monkeypatch, tmp_path):
    _run(_payload(), monkeypatch, tmp_path)
    _, rows = _run(_payload(), monkeypatch, tmp_path)
    assert len(rows) == 1


def test_other_tools_ignored(monkeypatch, tmp_path):
    code, rows = _run(_payload(tool="Bash"), monkeypatch, tmp_path)
    assert code == 0 and rows == []


def test_missing_id_still_logged(monkeypatch, tmp_path):
    _, rows = _run(_payload(response="ok"), monkeypatch, tmp_path)
    assert len(rows) == 1 and rows[0].message_id is None


def test_never_blocks_on_garbage():
    assert main(io.StringIO("not json")) == 0


def _home_env(home):
    # Minimal environment for a bare interpreter. Windows needs USERPROFILE (Path.home) and SYSTEMROOT
    # (winsock/ssl init); without them the child dies before our code runs, which is not what this tests.
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    if sys.platform == "win32":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return env


def test_runs_as_bare_script(tmp_path):
    db = tmp_path / "m.db"
    proc = subprocess.run(
        [sys.executable, "-I", str(SCRIPT)],
        input=json.dumps(_payload()), text=True, capture_output=True,
        env={"CIMCIME_MESSAGE_LOG": str(db), "PATH": "", **_home_env(tmp_path)},
    )
    assert proc.returncode == 0
    assert len(MessageLog(db).recent("42")) == 1


def test_hook_is_registered_in_owner_settings_example():
    # The agent definition tells Cimcime that replies are logged automatically. While the hook was
    # not registered (2026-12-05) no outbound row was written, so the watchdog saw every answered
    # message as unanswered and told the owner Cimcime was stuck. The hook calls `python3`, which on
    # Windows is often the Store stub, so it ships in the owner example (copied into the gitignored
    # .claude/settings.local.json), not in the shared .claude/settings.json.
    import json
    from pathlib import Path

    root = Path(__file__).parent.parent
    example = root / ".claude" / "settings.owner.example.json"
    hooks = json.loads(example.read_text(encoding="utf-8"))["hooks"]["PostToolUse"]
    entry = next(h for h in hooks if h["matcher"] == "mcp__plugin_telegram_telegram__reply")
    assert "src/cimcime/telegram_reply_hook.py" in entry["hooks"][0]["command"]
    assert (root / "src" / "cimcime" / "telegram_reply_hook.py").is_file()


def test_staged_english_replaces_sent_text_once(monkeypatch, tmp_path):
    from cimcime.telegram_reply_hook import stage_english
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path / "m.db"))
    stage_english("42", "Status: all green")
    _, rows = _run(_payload(text="Durum: hepsi yesil"), monkeypatch, tmp_path)
    assert [r.text for r in rows] == ["Status: all green"]
    _, rows = _run(_payload(text="ikinci", response="sent (id: 778)"), monkeypatch, tmp_path)
    assert sorted(r.text for r in rows) == ["Status: all green", "ikinci"]


def test_stale_staged_english_is_ignored_and_removed(monkeypatch, tmp_path):
    import time
    from cimcime.telegram_reply_hook import STAGE_TTL_S, _stage_file, stage_english
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path / "m.db"))
    stage_english("42", "old english", now=time.time() - STAGE_TTL_S - 5)
    _, rows = _run(_payload(text="yeni"), monkeypatch, tmp_path)
    assert [r.text for r in rows] == ["yeni"]
    assert not _stage_file("42").exists()


def test_stage_is_per_chat(monkeypatch, tmp_path):
    from cimcime.telegram_reply_hook import stage_english
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path / "m.db"))
    stage_english("99", "for another chat")
    _, rows = _run(_payload(text="merhaba"), monkeypatch, tmp_path)
    assert [r.text for r in rows] == ["merhaba"]
