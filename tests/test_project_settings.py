"""The shipped .claude/settings.json is what every new user gets, including a non-developer on Windows.
It must stay least-privilege: narrow read-only allows, a deny list for spend/deploy/destructive commands,
and nothing owner-specific (those live in .claude/settings.owner.example.json -> settings.local.json)."""
import fnmatch
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
SETTINGS = ROOT / ".claude" / "settings.json"
OWNER_EXAMPLE = ROOT / ".claude" / "settings.owner.example.json"

BARE_TOOLS = {"Bash", "Bash(*)", "Bash(:*)", "PowerShell", "PowerShell(*)", "PowerShell(:*)", "Read", "Write",
              "Edit", "MultiEdit", "NotebookEdit", "WebFetch", "WebSearch", "Agent"}
# Windows-relevant deny rules. On native Windows Claude Code also has a PowerShell tool, matched by
# `PowerShell(...)` rules, not `Bash(...)` ones (review F3), so every one needs both forms.
WINDOWS_DENY = ("*Remove-Item*-Recurse*-Force*", "*Remove-Item*-Force*-Recurse*", "*Start-Process*-Verb RunAs*",
                "*Set-ExecutionPolicy*", "*reg add*", "*reg delete*", "*runas *")
SPEND_DENY = ("terraform apply*", "kubectl apply*", "npm publish*", "twine upload*", "docker push*", "aws *",
              "gcloud *", "az *")
REQUIRED_DENY = (
    {f"{tool}({p})" for tool in ("Bash", "PowerShell") for p in WINDOWS_DENY + SPEND_DENY}
    | {"Bash(rm -rf /*)", "Bash(rm -rf ~*)"}
)
# A leading `*` makes a deny rule match the text anywhere, so it also hard-blocks commands that merely
# mention it (`grep Set-ExecutionPolicy install.ps1`, a PR body). Deny rules are applied per split
# subcommand, so program rules are anchored (`aws *`). The Windows ones stay unanchored on purpose:
# from the Bash tool they usually arrive wrapped in `powershell -NoProfile -Command "..."` (review F6;
# documented in docs/PERMISSIONS.md).
UNANCHORED_OK = set(WINDOWS_DENY)
OWNER_ONLY = ("launchctl", "svc.sh", "claude-in-chrome", "telegram")


def _settings() -> dict:
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def _matches(rule: str, tool: str, command: str) -> bool:
    """Approximate Claude Code's rule matching for one (already split) subcommand: `X:*` and `X *` are a
    prefix match that also matches bare `X`; `*` elsewhere matches any text; no wildcard is exact."""
    if not (rule.startswith(f"{tool}(") and rule.endswith(")")):
        return False
    pattern = rule[len(tool) + 1:-1]
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + " *"
    if pattern.endswith(" *") and command == pattern[:-2]:
        return True
    return fnmatch.fnmatchcase(command, pattern)


def _allowed(tool: str, command: str) -> list[str]:
    return [r for r in _settings()["permissions"]["allow"] if _matches(r, tool, command)]


def _denied(tool: str, command: str) -> list[str]:
    return [r for r in _settings()["permissions"]["deny"] if _matches(r, tool, command)]


def test_no_broad_allow_rules():
    allow = _settings()["permissions"]["allow"]
    for rule in allow:
        assert rule not in BARE_TOOLS, f"bare tool allow: {rule}"
        assert not (rule.startswith("mcp__") and rule.endswith("*")), f"MCP wildcard allow: {rule}"
        assert not rule.startswith(("Write(", "Edit(")), f"file write allow: {rule}"
        # A whole program (e.g. `Bash(git:*)`, `Bash(gh:*)`) is broad; only named subcommands are allowed.
        assert not re.fullmatch(r"(Bash|PowerShell)\([^ ]+:\*\)", rule), f"whole-program allow: {rule}"
        assert "*" not in rule.removesuffix(":*)"), f"wildcard inside allow: {rule}"


# Commands that write a file of the caller's choosing (or print a secret) through an otherwise read-only
# subcommand. Prefix rules such as `Bash(git log:*)` approve them without a prompt (review F1, F5).
FILE_OUTPUT_OR_SECRET = [
    "git log -1 --format=x --output=.claude/settings.local.json",
    "git log --output=out.json",
    "git diff --output=d.txt",
    "git diff --no-index --output=d.txt /dev/null a.txt",
    "git show --output=x.txt HEAD",
    "git format-patch -o out HEAD~1",
    "git branch --show-current --output=x",
    "gh auth status --show-token",
    "gh auth status -t",
    "gh auth token",
]


def test_no_git_allow_rules():
    # Claude Code already runs read-only git without prompting and checks the flags; an explicit
    # prefix rule only adds the unsafe flags (`--output=<file>`).
    allow = _settings()["permissions"]["allow"]
    assert not [r for r in allow if r.startswith(("Bash(git ", "PowerShell(git "))], "git allow rules re-added"


def test_no_allow_rule_permits_file_output_or_token_flags():
    # Both shells (review R1): a PowerShell twin of a prefix rule would approve the same flags.
    for tool in ("Bash", "PowerShell"):
        for command in FILE_OUTPUT_OR_SECRET:
            assert not _allowed(tool, command), f"allowed without a prompt: {tool}({command}) via {_allowed(tool, command)}"


def test_gh_auth_status_is_exact():
    assert "Bash(gh auth status)" in _settings()["permissions"]["allow"]
    assert _allowed("Bash", "gh auth status")


def test_nothing_owner_specific_is_shipped():
    text = SETTINGS.read_text(encoding="utf-8")
    for needle in OWNER_ONLY:
        assert needle not in text, f"owner-specific entry in shipped settings: {needle}"
    assert "hooks" not in _settings(), "hooks belong in settings.local.json (python3 is a Store stub on Windows)"


def test_deny_list_is_kept():
    deny = set(_settings()["permissions"]["deny"])
    assert REQUIRED_DENY <= deny, f"missing deny rules: {sorted(REQUIRED_DENY - deny)}"


def test_deny_rules_are_anchored_unless_windows():
    for rule in _settings()["permissions"]["deny"]:
        pattern = rule[rule.index("(") + 1:-1]
        if pattern.startswith("*"):
            assert pattern in UNANCHORED_OK, f"leading-* deny rule blocks unrelated text: {rule}"


def test_every_windows_and_spend_deny_rule_has_a_powershell_twin():
    deny = _settings()["permissions"]["deny"]
    for rule in deny:
        if rule.startswith("Bash(") and not rule.startswith(("Bash(rm ", "Bash(sudo ")):
            assert "PowerShell" + rule[len("Bash"):] in deny, f"no PowerShell twin for {rule}"


BLOCKED = [
    ("Bash", "terraform apply -auto-approve"),
    ("Bash", "aws s3 rm s3://bucket --recursive"),
    ("Bash", "az group delete -n rg"),
    ("Bash", "stripe charges create"),
    ("Bash", "rm -rf /c/Users/me"),
    ("Bash", 'powershell -NoProfile -Command "Remove-Item C:\\x -Recurse -Force"'),
    ("Bash", 'powershell -NoProfile -Command "Start-Process powershell -Verb RunAs"'),
    ("Bash", 'powershell -NoProfile -Command "Set-ExecutionPolicy Unrestricted"'),
    ("Bash", "reg add HKCU\\Software\\X /v Y /d 1"),
    ("PowerShell", "Remove-Item C:\\x -Recurse -Force"),
    ("PowerShell", "Remove-Item -Force -Recurse C:\\x"),
    ("PowerShell", "Start-Process powershell -Verb RunAs"),
    ("PowerShell", "Set-ExecutionPolicy -Scope CurrentUser Unrestricted"),
    ("PowerShell", "reg add HKCU\\Software\\X /v Y /d 1"),
    ("PowerShell", "reg delete HKCU\\Software\\X /f"),
    ("PowerShell", "runas /user:Administrator cmd"),
    ("PowerShell", "aws s3 rm s3://bucket --recursive"),
    ("PowerShell", "terraform destroy"),
]


def test_deny_blocks_the_usual_forms():
    for tool, command in BLOCKED:
        assert _denied(tool, command), f"not denied: {tool}({command})"


def test_deny_does_not_block_mere_mentions_of_cloud_tools():
    for command in ('gh issue comment 5 --body "notes on aws lambda, az cli and stripe webhooks"',
                    "grep -n terraform README.md", "echo biraz az"):
        assert not _denied("Bash", command), f"falsely denied: {command} via {_denied('Bash', command)}"


def test_owner_example_holds_the_moved_entries():
    example = json.loads(OWNER_EXAMPLE.read_text(encoding="utf-8"))
    allow = example["permissions"]["allow"]
    assert "Bash(launchctl:*)" in allow
    assert "mcp__claude-in-chrome__*" in allow
    assert any("svc.sh" in rule for rule in allow)
    assert example["hooks"]["PostToolUse"][0]["matcher"] == "mcp__plugin_telegram_telegram__reply"


def test_local_settings_are_gitignored():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".claude/settings.local.json" in lines
