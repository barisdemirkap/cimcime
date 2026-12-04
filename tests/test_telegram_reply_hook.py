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
