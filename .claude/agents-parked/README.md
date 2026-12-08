# Parked agents

These 12 agents (the 11 category agents in `CATEGORY_SLUGS` plus `topic-agent`) belong to the
Learning Phase loop. They were unused, and Claude Code lists every file in `.claude/agents/` in
each turn (about 830-950 tokens per turn), so they were moved here. Claude Code does not scan this
directory, so they are not loaded.

To restore them (explicit, owner-initiated only; ADR-0003 forbids automatic re-entry to Learning):

    uv run python -m cimcime.cli unpark-agents

This moves every file back into `.claude/agents/`. Agents are loaded at session start, so restart
the session afterwards. `git revert` of the parking commit also works.

`phase-check` reports the parked agents and a hint while any are parked.
