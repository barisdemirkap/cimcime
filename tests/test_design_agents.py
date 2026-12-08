"""design-critic agent (review-only) and design-plan skill: frontmatter and key rules."""
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _frontmatter(path: Path) -> dict:
    head = path.read_text(encoding="utf-8").split("---", 2)[1]
    return {k.strip(): v.strip() for k, v in (line.split(":", 1) for line in head.strip().splitlines())}


def test_design_critic_is_review_only():
    path = REPO / ".claude" / "agents" / "design-critic.md"
    fm = _frontmatter(path)
    assert fm["name"] == "design-critic" and fm["model"] == "sonnet"
    assert [t.strip() for t in fm["tools"].split(",")] == ["Read", "Glob", "Grep"]
    text = path.read_text(encoding="utf-8")
    for phrase in ("not calibrated", "WCAG 2.2 AA", "Must-fix", "Should-fix", "Consider", "İ/ı", "tr-TR"):
        assert phrase in text, phrase


def test_design_plan_skill():
    path = REPO / ".claude" / "skills" / "design-plan" / "SKILL.md"
    fm = _frontmatter(path)
    assert fm["name"] == "design-plan" and fm["description"]
    text = path.read_text(encoding="utf-8")
    for phrase in ("Page inventory", "Token plan", "data sheet", "After-states", "Fidelity ledger"):
        assert phrase.lower() in text.lower(), phrase


def test_ui_skills_doc_names_the_inspiration_without_copying():
    text = (REPO / "docs" / "agents" / "ui-skills.md").read_text(encoding="utf-8")
    assert "tguin/design-studio-kit" in text and "all rights reserved" in text
