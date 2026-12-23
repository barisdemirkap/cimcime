"""Commands that never touch GitHub must run with no repo configured: the translator staged a reply from a
scratch folder and got "No GitHub repo configured". Temp paths only."""
import json
import sys

import pytest

from cimcime import cli, config
from cimcime.message_log import MessageLog

NO_GITHUB = [
    ["stage-english", "7", "hello", "-q"],
    ["log-message", "7", "inbound", "hi"],
    ["recent-messages", "7"],
    ["unanswered-messages", "7"],
    ["ack-missed", "7"],
    ["log-decision", "p", "d"],
    ["recent-decisions"],
    ["delegate-summarize", "text"],
    ["log-delegation", "haiku"],
    ["recent-delegations"],
]
NEEDS_GITHUB = [
    ["get-topic", "t"],
    ["update-status", "t", "needs-research"],
    ["add-finding", "t", "f"],
    ["flag-needs-better-sources", "t"],
    ["category-status", "c"],
    ["category-rollup", "c"],
    ["phase-check"],
    ["get-phase"],
    ["set-phase", "research"],
    ["seed", "--dry-run"],
]


@pytest.fixture(autouse=True)
def no_repo(tmp_path, monkeypatch):
    """A folder with no git remote and no cimcime.toml, and no repo in the environment or user config."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.delenv("CIMCIME_REPO", raising=False)
    monkeypatch.delenv("CIMCIME_CONFIG", raising=False)
    monkeypatch.setattr(config, "user_config_dir", lambda: tmp_path / "config")
    monkeypatch.setenv("CIMCIME_MESSAGE_LOG", str(tmp_path / "messages.db"))
    MessageLog(tmp_path / "messages.db")  # ack-missed reads an existing log
    monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(cli, "delegate_summarize", lambda *a, **k: "summary")  # no local model call
    with pytest.raises(config.ConfigError):
        config.get_repo()


def _main(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["cimcime", *argv])
    cli.main()


@pytest.mark.parametrize("argv", NO_GITHUB, ids=lambda a: a[0])
def test_command_without_github_needs_no_repo(argv, monkeypatch, capsys):
    _main(argv, monkeypatch)
    assert isinstance(json.loads(capsys.readouterr().out), dict)


@pytest.mark.parametrize("argv", NEEDS_GITHUB, ids=lambda a: a[0])
def test_github_command_still_asks_for_a_repo(argv, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exit_info:
        _main(argv, monkeypatch)
    assert exit_info.value.code == 1
    assert "No GitHub repo configured" in capsys.readouterr().err


def test_every_main_parser_command_is_classified_here():
    assert {a[0] for a in NO_GITHUB + NEEDS_GITHUB} == cli._main_commands()
