"""Token audit 2026-12-07 items 1, 3, 5 and 7: the lean worker agent and the shortened orchestrator prompt."""
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


# -- items 1, 3, 7: agent files ------------------------------------------------------------------------

def _frontmatter(name):
    head = (REPO / ".claude" / "agents" / f"{name}.md").read_text(encoding="utf-8").split("---", 2)[1]
    return {k.strip(): v.strip() for k, v in (line.split(":", 1) for line in head.strip().splitlines())}


def test_lean_worker_agent():
    fm = _frontmatter("worker")
    assert fm["name"] == "worker" and fm["model"] == "sonnet"  # model profiles 2026-12-08: no silent opus fallback
    assert [t.strip() for t in fm["tools"].split(",")] == ["Read", "Write", "Edit", "Bash"]
    assert "general-purpose only when" in fm["description"]


def test_scratch_folder_rule():
    """2026-12-25: a wildcard delete in the scratch folder all agents of a session share took another job's database."""
    def text(path):
        return " ".join((REPO / path).read_text(encoding="utf-8").split())

    worker = text(".claude/agents/worker.md")
    for rule in ("own subfolder, named after the job", "databases included", "delete only that subfolder, by its full name",
                 "never use a wildcard", "never delete the shared folder", "permanent folder under `~/Projects`"):
        assert rule in worker, rule
    # other agent types do not read worker.md, so the orchestrator passes the rule on
    assert "`worker.md`'s scratch rule; put it in other agents' prompts" in text(".claude/agents/cimcime.md")
    for path in (".claude/skills/break-ui/SKILL.md", "docs/agents/ui-skills.md"):
        assert "your own subfolder of the scratch folder" in text(path), path


def test_orchestrator_prompt_is_short_and_keeps_its_rules():
    text = (REPO / ".claude" / "agents" / "cimcime.md").read_text(encoding="utf-8")
    # 13k, not 10k: the owner's never-skip rules stay inline (review of PR #211 restored the ones the cut dropped).
    # 13.1k: the owner-approved one-sentence profiles note (2026-12-08).
    # 13.3k: the runner-checkout rule (postmortem 2026-12-08 follow-up, 2026-12-09).
    # 14.4k: usage stop 98%, Fable declaration, job size, outcomes (owner tg 4895, 2026-12-22).
    # 14.7k: no-leftovers clone rule (owner decision 2026-12-23).
    assert len(text) < 14_700
    for rule in ("Message log (never skip)", "Decision log (never skip)", "Model picker (owner m2332)",
                 "Usage guard", "usage-check", "stop_dev", "Operational claims (owner 2026-12-04",
                 "Approval gates (ADR-0001)", "Language (owner rule", "turkish-translator", "stage-english",
                 "dispatch `worker`", "3+ git/gh/ssh/sqlite3"):
        assert rule in text, rule
    assert "full-price reasoning" not in text  # the inaccurate translation claim is gone
    for doc in ("board-procedure", "learning-phase", "remote-devices", "alfred-loop", "voice"):
        assert f"docs/agents/{doc}.md" in text and (REPO / "docs" / "agents" / f"{doc}.md").is_file()
