"""Cimcime on a computer that is not the author's: logged out, no data yet, another owner, another language."""
import json
import subprocess
import sys

import pytest

from cimcime import cli, state_store


def _main(monkeypatch, capsys, *argv):
    """(exit code, stdout, stderr) of the real entry point."""
    monkeypatch.setattr(sys, "argv", ["cimcime", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    out = capsys.readouterr()
    return exc.value.code, out.out, out.err


def _gh(monkeypatch, error):
    def run(cmd, **kwargs):
        raise error(cmd)

    monkeypatch.setenv("CIMCIME_REPO", "someone/state")
    monkeypatch.setattr(state_store.subprocess, "run", run)


def _failed(rc, stderr):
    return lambda cmd: subprocess.CalledProcessError(rc, cmd, output="", stderr=stderr)


# -- gh logged out, missing or refused -------------------------------------------------------------------

@pytest.mark.parametrize("error, says", [
    (_failed(4, "To get started with GitHub CLI, please run:  gh auth login\n"), "gh auth login"),
    (_failed(1, "HTTP 401: Bad credentials (https://api.github.com/graphql)\n"), "gh auth login"),
    (_failed(1, "GraphQL: Could not resolve to a Repository with the name 'someone/state'. (repository)\n"), "someone/state"),
    (_failed(1, "error connecting to api.github.com\n"), "error connecting to api.github.com"),
    (lambda cmd: FileNotFoundError(2, "No such file or directory", "gh"), "cli.github.com"),
])
def test_store_command_says_what_to_do_when_gh_fails(monkeypatch, capsys, error, says):
    _gh(monkeypatch, error)
    code, out, err = _main(monkeypatch, capsys, "get-phase")
    assert code == 1 and out == ""
    assert says in err and "Traceback" not in err


def test_store_command_without_a_repo_says_what_to_do(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("CIMCIME_REPO", raising=False)
    monkeypatch.setattr("cimcime.config.config_paths", lambda: [])
    monkeypatch.chdir(tmp_path)  # no git remote here
    code, out, err = _main(monkeypatch, capsys, "get-phase")
    assert code == 1 and out == "" and "cimcime init" in err


def test_another_missing_file_is_not_blamed_on_gh(monkeypatch):
    _gh(monkeypatch, lambda cmd: FileNotFoundError(2, "No such file or directory", "/some/other/file"))
    monkeypatch.setattr(sys, "argv", ["cimcime", "get-phase"])
    with pytest.raises(FileNotFoundError):
        cli.main()


# -- ci-audit looks at the configured owner's repos ------------------------------------------------------

def _gh_listing(seen):
    def runner(cmd, *a, **k):
        seen.append(cmd)
        return (0, "someone/a\nbarisdemirkap/b\n", "") if "user/repos" in " ".join(cmd) else (1, "", "404 Not Found")
    return runner


def test_ci_audit_uses_the_configured_owner(monkeypatch, capsys):
    from cimcime import ci_audit

    monkeypatch.setenv("CIMCIME_REPO", "someone/state")
    seen = []
    assert ci_audit.run([], _gh_listing(seen)) == 0
    assert json.loads(capsys.readouterr().out)["repos"] == 1
    assert any("repos/someone/a/" in part for cmd in seen for part in cmd)
    assert not any("barisdemirkap" in part for cmd in seen for part in cmd)


def test_ci_audit_without_an_owner_says_so(monkeypatch, capsys, tmp_path):
    from cimcime import ci_audit

    monkeypatch.delenv("CIMCIME_REPO", raising=False)
    monkeypatch.setattr("cimcime.config.config_paths", lambda: [])
    monkeypatch.chdir(tmp_path)
    seen = []
    assert ci_audit.run([], _gh_listing(seen)) == 3 and not seen
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and "--owner" in out["error"]
    assert ci_audit.run(["--repo", "o/r"], _gh_listing(seen)) == 0  # named repos need no owner
