import sys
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


@pytest.mark.parametrize("repo, says", [("YOU/cimcime-state", "replace YOU"), ("<user>/cimcime-state", "owner/name")])
def test_init_refuses_a_placeholder_from_the_docs(tmp_path, monkeypatch, repo, says):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match=says):
        init_cmd.write_config(repo, local=True)
    assert not (tmp_path / "cimcime.toml").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="needs a shell script on PATH")
def test_a_tool_that_does_not_run_is_not_ok(tmp_path, monkeypatch):
    from cimcime import doctor

    tool = tmp_path / "git"
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    for body, ok, says in (("echo 'no developer tools' >&2; exit 1", False, "no developer tools"),
                           ("exit 1", False, "does not run"), ("echo git version 2", True, "git version 2")):
        tool.write_text(f"#!/bin/sh\n{body}\n")
        tool.chmod(0o755)
        check = doctor._tool_check("git", ["--version"], "Install it")
        assert check.ok is ok and says in check.detail and ok != ("Install it" in check.detail)


def test_state_repo_check(tmp_path, monkeypatch):
    from cimcime import config, doctor

    monkeypatch.delenv("CIMCIME_REPO", raising=False)
    path = tmp_path / "cimcime.toml"
    monkeypatch.setattr(config, "config_paths", lambda: [path])
    monkeypatch.setattr(config, "_repo_from_git_remote", lambda: "author/cimcime")
    skipped = doctor.state_repo_check()
    assert not skipped.ok and not skipped.required
    assert "author/cimcime" in skipped.detail and "cimcime init" in skipped.detail
    monkeypatch.setattr(config, "_repo_from_git_remote", lambda: None)
    assert "no repository is configured" in doctor.state_repo_check().detail
    path.write_text("[broken")
    assert not doctor.state_repo_check().ok
    path.write_text('repo = "someone/state"')
    assert doctor.state_repo_check() == Check("state repository", True, "someone/state", required=False)
    assert "state repository" in {c.name for c in run_checks()}


def test_windows_files_are_not_judged_by_posix_permissions(tmp_path):
    from cimcime.doctor import data_protection_checks

    log = tmp_path / ".claude" / "channels" / "telegram" / "messages.db"
    log.parent.mkdir(parents=True)
    log.touch(0o666)
    log.chmod(0o666)
    assert data_protection_checks(home=tmp_path, platform="win32") == []
    assert any(c.name == "perms messages.db" and not c.ok for c in data_protection_checks(home=tmp_path, platform="other"))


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
