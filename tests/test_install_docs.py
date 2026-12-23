"""The install docs, the installers and the code must say the same thing to a new user."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DOCS = ("README.md", "docs/FIRST-INSTALL-CHECKLIST.md", "docs/WINDOWS-SETUP.md", "docs/PERMISSIONS.md")


def _read(name: str) -> str:
    return (REPO / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", DOCS)
def test_cimcime_is_started_in_the_mode_that_asks(name):
    """Claude Code 2.1.283 and newer starts in auto mode unless told otherwise; the docs promise that it asks."""
    starts = re.findall(r"^.*claude [^`\n]*--agent cimcime.*$", _read(name), re.MULTILINE)
    assert starts
    for line in starts:
        assert "--permission-mode manual" in line or "`claude --agent cimcime` (agents and skills)" in line, line


def test_both_installers_name_the_same_next_steps_in_order():
    for name in ("install.sh", "install.ps1"):
        text = _read(name).split("Next steps", 1)[1]
        places = [text.index(step) for step in
                  ("gh auth login", "gh repo create cimcime-state --private", "cimcime init YOU/cimcime-state", "cimcime doctor")]
        assert places == sorted(places), name


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh is for macOS and Linux")
def test_install_sh_stops_when_git_is_there_but_cannot_run(tmp_path):
    """/usr/bin/git on a Mac without the command line tools."""
    for tool, code in (("git", "exit 1"), ("uv", f"touch '{tmp_path}/uv-ran'"), ("curl", f"touch '{tmp_path}/curl-ran'")):
        (tmp_path / tool).write_text(f"#!/bin/sh\n{code}\n")
        (tmp_path / tool).chmod(0o755)
    res = subprocess.run(["/bin/sh", str(REPO / "install.sh")], capture_output=True, text=True,
                         env={**os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert res.returncode == 1 and "xcode-select --install" in res.stdout
    assert not (tmp_path / "uv-ran").exists() and not (tmp_path / "curl-ran").exists()
