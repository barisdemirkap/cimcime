"""Static checks on install.ps1: it must refuse elevation, ask before installing, use only the exact
official winget IDs, and download nothing else (the old uv bootstrap piped astral.sh into iex)."""
import re
from pathlib import Path

SCRIPT = (Path(__file__).parent.parent / "install.ps1").read_text(encoding="utf-8")


def test_refuses_to_run_elevated():
    assert "WindowsBuiltInRole]::Administrator" in SCRIPT


def test_installs_only_known_winget_ids_after_asking():
    for pkg in ("Git.Git", "GitHub.cli", "astral-sh.uv"):
        assert f'Id = "{pkg}"' in SCRIPT
    assert "winget install --id $t.Id -e --source winget" in SCRIPT
    assert "Read-Host" in SCRIPT


def test_no_other_downloads_or_policy_changes():
    code = "\n".join(line for line in SCRIPT.splitlines() if not line.lstrip().startswith("#"))
    for forbidden in ("irm ", "Invoke-WebRequest", "Invoke-RestMethod", "iwr ", "Set-ExecutionPolicy", "RunAs"):
        assert forbidden not in code, forbidden


def test_never_exits_the_host_shell():
    # Under `irm ... | iex` an `exit` closes the user's PowerShell window; the script returns instead.
    code = "\n".join(line for line in SCRIPT.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"(^\s*|[;{]\s*)exit\b", code, re.MULTILINE)
