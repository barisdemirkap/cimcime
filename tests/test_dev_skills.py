"""The developer skills (docs/agents/dev-skills.md) stay short, sourced, dated and cheap to list."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "docs" / "agents" / "dev-skills.md"
MAX_DESCRIPTION_CHARS = 320   # about 100 tokens each in every session that lists skills
MAX_BODY_LINES = 80


def dev_skills() -> list[str]:
    """Skill names from the register table: rows that start with a backticked name and say `active`."""
    rows = re.findall(r"^\| `([a-z-]+)` \|.*\| active \|", REGISTER.read_text(), flags=re.M)
    assert rows, "no active developer skill in the register"
    return rows


def parts(name: str) -> tuple[dict, str]:
    text = (ROOT / ".claude" / "skills" / name / "SKILL.md").read_text()
    _, front, body = text.split("---\n", 2)
    meta = dict(line.split(": ", 1) for line in front.strip().splitlines())
    return meta, body


@pytest.mark.parametrize("name", dev_skills())
def test_skill_shape(name):
    meta, body = parts(name)
    assert meta["name"] == name
    assert len(meta["description"]) <= MAX_DESCRIPTION_CHARS
    assert "read this file first" in meta["description"], "the description must tell a dispatcher how a worker gets it"
    assert len(body.splitlines()) <= MAX_BODY_LINES
    assert re.search(r"^Version \d+, \d{4}-\d{2}-\d{2}\.", body, flags=re.M)
    for heading in ("## When to use", "## Checklist", "## Feedback", "## Sources"):
        assert heading in body, heading
    assert re.search(r"^1\. \*\*", body, flags=re.M), "checklist rows are numbered and start with the rule in bold"
    assert body.count("https://") >= 2, "link primary sources"


@pytest.mark.parametrize("name", dev_skills())
def test_skill_does_not_carry_roadmap_content(name):
    """roadmap.sh's terms allow personal use and links only (docs/agents/dev-skills.md, Licence)."""
    _, body = parts(name)
    assert "roadmap.sh" not in body


def test_register_budget():
    names = dev_skills()
    assert len(names) <= 6, "prefer few: every listed description costs tokens in every session"
    total = sum(len(parts(n)[0]["description"]) for n in names)
    assert total <= MAX_DESCRIPTION_CHARS * len(names)


def test_pilot_tasks_are_complete():
    tasks = ROOT / "docs" / "dev-skills" / "pilot" / "tasks"
    for task in sorted(p for p in tasks.iterdir() if p.is_dir()):
        assert (task / "fixture").is_dir() and (task / "prompt.md").is_file() and (task / "check.py").is_file(), task
