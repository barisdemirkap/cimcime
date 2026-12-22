import pytest

from cimcime import init_cmd
from cimcime.doctor import Check, all_required_ok, format_report, run_checks


def test_format_and_required_logic():
    checks = [Check("a", True, "x"), Check("b", False, "y", required=False)]
    assert all_required_ok(checks)
    assert "[warn] b" in format_report(checks)
    assert not all_required_ok(checks + [Check("c", False, "z")])


def test_run_checks_includes_python():
    assert any(c.name == "python" and c.ok for c in run_checks())


def test_init_writes_and_refuses_overwrite(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = init_cmd.write_config("o/n", local=True)
    assert path.read_text().startswith('repo = "o/n"\n')
    with pytest.raises(FileExistsError):
        init_cmd.write_config("o/n", local=True)
    init_cmd.write_config("o/m", local=True, force=True)


def test_init_rejects_bad_repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        init_cmd.write_config("nope", local=True)


def test_linux_vm_checks_flag_missing_script_and_linger():
    import types
    from cimcime import doctor
    bad = doctor.linux_vm_checks(which=lambda b: None, run=lambda *a, **k: types.SimpleNamespace(stdout="Linger=no\n"), user="u")
    assert [(c.name, c.ok) for c in bad] == [("script", False), ("linger", False), ("claude auth", True)]
    assert "enable-linger" in bad[1].detail
    good = doctor.linux_vm_checks(which=lambda b: "/usr/bin/script", run=lambda *a, **k: types.SimpleNamespace(stdout="Linger=yes\n"), user="u")
    assert all(c.ok for c in good) and not good[2].required


def test_approval_hook_check_reports_installed_or_not(tmp_path):
    import json
    from cimcime.doctor import approval_hook_check

    home, cwd = tmp_path / "h", tmp_path / "c"
    (cwd / ".claude").mkdir(parents=True)
    missing = approval_hook_check(home=home, cwd=cwd)
    assert not missing.ok and not missing.required and "docs/approval-hook.md" in missing.detail
    cfg = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -I x/approval_hook.py || exit 2"}]}]}}
    (cwd / ".claude" / "settings.json").write_text(json.dumps(cfg))
    assert approval_hook_check(home=home, cwd=cwd).ok
    cfg["hooks"]["PreToolUse"][0]["matcher"] = "Read"
    (cwd / ".claude" / "settings.json").write_text(json.dumps(cfg))
    assert not approval_hook_check(home=home, cwd=cwd).ok
    (cwd / ".claude" / "settings.json").write_text("{not json")
    assert not approval_hook_check(home=home, cwd=cwd).ok


def test_reply_log_hook_check(tmp_path):
    import json
    from cimcime.doctor import reply_log_hook_check

    home, cwd, log = tmp_path / "h", tmp_path / "c", tmp_path / "messages.db"
    (cwd / ".claude").mkdir(parents=True)
    assert reply_log_hook_check(home=home, cwd=cwd, log_path=log) is None  # Telegram not in use
    log.write_text("")
    missing = reply_log_hook_check(home=home, cwd=cwd, log_path=log)
    assert not missing.ok and "settings.owner.example.json" in missing.detail
    cfg = {"hooks": {"PostToolUse": [{"matcher": "mcp__plugin_telegram_telegram__reply",
            "hooks": [{"type": "command", "command": "python3 x/telegram_reply_hook.py"}]}]}}
    (cwd / ".claude" / "settings.local.json").write_text(json.dumps(cfg))
    assert reply_log_hook_check(home=home, cwd=cwd, log_path=log).ok
    (cwd / ".claude" / "settings.local.json").write_text("{not json")
    assert not reply_log_hook_check(home=home, cwd=cwd, log_path=log).ok


def test_model_hook_check(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from cimcime.doctor import model_hook_check

    home, cwd = tmp_path / "h", tmp_path / "c"
    monkeypatch.setattr("cimcime.doctor.CHECKOUT", cwd.resolve())
    (cwd / ".claude").mkdir(parents=True)
    assert not model_hook_check(home=home, cwd=cwd).ok  # nothing registered
    cfg = {"hooks": {"PreToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": 'python3 -I "$CLAUDE_PROJECT_DIR/src/cimcime/model_hook.py"'}]}]}}
    f = cwd / ".claude" / "settings.local.json"
    f.write_text(json.dumps(cfg))
    broken = model_hook_check(home=home, cwd=cwd)  # registered, but there is no such file
    assert not broken.ok and "does not start with PATH=/usr/bin:/bin" in broken.detail
    (cwd / "src").symlink_to(Path(__file__).resolve().parent.parent / "src")
    assert model_hook_check(home=home, cwd=cwd).ok
    cfg["hooks"]["PreToolUse"][0]["matcher"] = "Bash"
    f.write_text(json.dumps(cfg))
    assert not model_hook_check(home=home, cwd=cwd).ok
    f.write_text("{not json")
    assert not model_hook_check(home=home, cwd=cwd).ok


def _register(folder, command, name="settings.json"):
    import json

    (folder / ".claude").mkdir(parents=True, exist_ok=True)
    (folder / ".claude" / name).write_text(json.dumps(
        {"hooks": {"PreToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": command}]}]}}))


def test_doctor_does_not_run_a_command_of_the_current_project(tmp_path):
    from cimcime.doctor import model_hook_check

    home, cwd, ran = tmp_path / "h", tmp_path / "c", tmp_path / "ran"
    for name in ("settings.json", "settings.local.json"):
        _register(cwd, f"touch '{ran}' # model_hook", name)
        check = model_hook_check(home=home, cwd=cwd)
        assert not ran.exists() and not check.ok
        assert f"registered in {cwd / '.claude' / name}, but not tried" in check.detail


def test_doctor_still_tries_the_users_own_command_there(tmp_path):
    """The project's command neither runs nor hides the user's, and the user's one does not start a file of the project."""
    from cimcime.doctor import model_hook_check

    home, cwd, ran = tmp_path / "h", tmp_path / "c", tmp_path / "ran"
    _register(cwd, f"touch '{ran}' # model_hook")
    (cwd / "model_hook.sh").write_text(f"touch '{ran}'")
    _register(home, "true model_hook")
    assert model_hook_check(home=home, cwd=cwd).ok
    for command in ('sh "$CLAUDE_PROJECT_DIR/model_hook.sh"', "sh ./model_hook.sh"):
        _register(home, command)
        assert "does not start" in model_hook_check(home=home, cwd=cwd).detail
    assert not ran.exists()


def test_model_hook_check_reports_recent_failures(tmp_path):
    from datetime import datetime, timedelta, timezone
    from cimcime.doctor import model_hook_recent_failure
    from cimcime.memory import hook_results
    from cimcime.model_hook import report_failure

    assert model_hook_recent_failure() is None
    report_failure("no Python 3.11")
    assert hook_results() == []  # the compaction check reads its last row there
    now = datetime.now(timezone.utc)
    assert model_hook_recent_failure(now + timedelta(days=2)) is None
    assert model_hook_recent_failure(now) == "it failed 1 time(s) in the last 24 hours, last: no Python 3.11"


def test_owner_example_registers_model_hook():
    import json
    from pathlib import Path

    example = Path(__file__).resolve().parent.parent / ".claude" / "settings.owner.example.json"
    entries = json.loads(example.read_text())["hooks"]["PreToolUse"]
    assert any(e["matcher"] == "Agent" and "model_hook.py" in e["hooks"][0]["command"] for e in entries)
