"""The shipped .claude/settings.json is what every new user gets, including a non-developer on Windows.
It must stay least-privilege: narrow read-only allows, a deny list for spend/deploy/destructive commands,
and nothing owner-specific (those live in .claude/settings.owner.example.json -> settings.local.json)."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
SETTINGS = ROOT / ".claude" / "settings.json"
OWNER_EXAMPLE = ROOT / ".claude" / "settings.owner.example.json"

BARE_TOOLS = {"Bash", "Bash(*)", "Bash(:*)", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit",
              "WebFetch", "WebSearch", "Agent"}
REQUIRED_DENY = {
    "Bash(*terraform apply*)", "Bash(*kubectl apply*)", "Bash(*npm publish*)", "Bash(*twine upload*)",
    "Bash(*docker push*)", "Bash(*aws *)", "Bash(*gcloud *)", "Bash(*az *)", "Bash(rm -rf /*)",
    "Bash(rm -rf ~*)", "Bash(*Remove-Item*-Recurse*-Force*)", "Bash(*Start-Process*-Verb RunAs*)",
    "Bash(*Set-ExecutionPolicy*)", "Bash(*reg add*)",
}
OWNER_ONLY = ("launchctl", "svc.sh", "claude-in-chrome", "telegram")


def _settings() -> dict:
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def test_no_broad_allow_rules():
    allow = _settings()["permissions"]["allow"]
    for rule in allow:
        assert rule not in BARE_TOOLS, f"bare tool allow: {rule}"
        assert not (rule.startswith("mcp__") and rule.endswith("*")), f"MCP wildcard allow: {rule}"
        assert not rule.startswith(("Write(", "Edit(")), f"file write allow: {rule}"
        # A whole program (e.g. `Bash(git:*)`, `Bash(gh:*)`) is broad; only named subcommands are allowed.
        assert not re.fullmatch(r"Bash\([^ ]+:\*\)", rule), f"whole-program allow: {rule}"
        assert "*" not in rule.removesuffix(":*)"), f"wildcard inside allow: {rule}"


def test_nothing_owner_specific_is_shipped():
    text = SETTINGS.read_text(encoding="utf-8")
    for needle in OWNER_ONLY:
        assert needle not in text, f"owner-specific entry in shipped settings: {needle}"
    assert "hooks" not in _settings(), "hooks belong in settings.local.json (python3 is a Store stub on Windows)"


def test_deny_list_is_kept():
    deny = set(_settings()["permissions"]["deny"])
    assert REQUIRED_DENY <= deny, f"missing deny rules: {sorted(REQUIRED_DENY - deny)}"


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
