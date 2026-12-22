#!/usr/bin/env python3
"""Claude Code PreToolUse hook on the `Agent` tool: picks the model automatically.

Description convention (the first thing in the Agent `description`):
  `[kind complexity risk] Title`  e.g. `[edit high low] Fix the parser`; complexity (low|med|high|very_high)
                                  and risk (low|high) are optional and default to med / low.
  `[pinned]` / `[pinned:<model>]` for an agent pinned to a model (steps down a tier from the watch threshold);
                                  bare `[pinned]` uses the `model` the caller passed.
The hook runs the existing picker (`cimcime.cli.pick_model`, the same logic as `cimcime model-select`) and
sets `model` through hookSpecificOutput.updatedInput. A refusal denies with the reason (and resets_at when
the worker cap is the cause) so the caller queues the job. No tag and no model: deny, telling the caller to
add the tag. No tag but an explicit model: allow unchanged, except an explicit Fable while `[models] fable` is
off, which becomes opus. An explicit old opus/sonnet id (`claude-opus-5-5`) becomes its alias, which resolves
to the current id (cimcime.models.MODEL_IDS, owner 2026-12-22). The active profile (`cimcime profile show`)
applies; `subagent_type` is passed as the agent name, which economy reads for opus pins. A topic-agent or
spot-checker call that Carmack's own model gate judges is left unchanged (`gated_by_carmack`). Internal errors fail open (allow) and are logged on stderr.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

try:
    from cimcime.cli import pick_model
    from cimcime.models import MODEL_IDS, stale_id
except ImportError:  # run as a bare script, package not installed
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from cimcime.cli import pick_model
    from cimcime.models import MODEL_IDS, stale_id

AGENT_TOOL = "Agent"
_TAG = re.compile(r"^\s*\[([^\]]*)\]")
COMPLEXITY = ("low", "med", "high", "very_high")
RISK = ("low", "high")
TAG_HELP = ("add a tag at the start of the Agent description: `[kind complexity risk] Title` "
            "(e.g. `[edit med low] Fix parser`; kinds: translation lookup formatting edit tests planning review "
            "security decision architecture design data_model complex_problem self_review), or "
            "`[pinned:<model>]` for a pinned agent, or pass an explicit `model`")


def parse_tag(description: object) -> tuple[str, str, str] | None:
    """(kind, complexity, risk) from the description's leading [..] tag, or None when there is no tag.
    Raises ValueError for a tag that cannot be understood."""
    if not isinstance(description, str):
        return None
    m = _TAG.match(description)
    if not m:
        return None
    parts = m.group(1).split()
    if not parts:
        raise ValueError("empty tag")
    kind, rest = parts[0], parts[1:]
    if len(rest) > 2:
        raise ValueError("too many words in tag")
    complexity = rest[0] if rest else "med"
    risk = rest[1] if len(rest) > 1 else "low"
    if complexity not in COMPLEXITY:
        raise ValueError(f"unknown complexity {complexity!r}")
    if risk not in RISK:
        raise ValueError(f"unknown risk {risk!r}")
    return kind, complexity, risk


def _out(decision: str, reason: str | None = None, updated: dict | None = None) -> dict:
    spec: dict = {"hookEventName": "PreToolUse", "permissionDecision": decision}
    if reason:
        spec["permissionDecisionReason"] = reason
    if updated is not None:
        spec["updatedInput"] = updated
    return {"hookSpecificOutput": spec}


def _fable_enabled() -> bool:
    from cimcime.config import fable_setting

    return fable_setting()[0]


def _explicit_model(tool_input: dict, given: object) -> dict | None:
    """An explicit model with no tag passes unchanged, except Fable while `[models] fable` is off (owner m3326:
    agents run on Opus and Sonnet only): it becomes opus, so a stray explicit model cannot spend Fable."""
    if str(given).strip().lower().startswith("fable") and not _fable_enabled():
        updated = dict(tool_input)
        updated["model"] = "opus"
        return _out("allow", "model hook: Fable is off ([models] fable = false); using opus", updated)
    return None


# Carmack's dispatch gate (its ADR-0026) picks the model of these two agents, so that no study is checked by the
# model that wrote it. A tier change here, after that gate judged the call, would undo it without a word.
CARMACK_AGENTS = ("topic-agent", "spot-checker")
CARMACK_MODELS = ("sonnet", "opus")  # what the gate can approve; it denies anything else
CARMACK_GATE = "ops/topic-cap-hook.sh"
CARMACK_GATE_FILES = (CARMACK_GATE, "ops/topic_cap_hook.py", "src/carmack/learner_model.py")


def _gate_registered(root: Path) -> bool:
    """Does this project's own settings file run Carmack's gate before an Agent call?"""
    try:
        entries = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        return any(
            (entry.get("matcher") or "*") in ("*", AGENT_TOOL)
            and any(CARMACK_GATE in str(hook.get("command", "")) for hook in entry["hooks"])
            for entry in entries
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def gated_by_carmack(tool_input: dict) -> bool:
    """Is this a call that Carmack's gate judges? All three must hold: the agent is one of the gate's two, the model
    it asks for is one the gate can approve, and the session's project (CLAUDE_PROJECT_DIR, which Claude Code sets for
    every hook) has the gate's files and registers it. The agent name alone proves nothing: any project can have a
    `topic-agent`. The gate runs in parallel with this hook, so its answer is not visible here; its deny still wins."""
    if tool_input.get("subagent_type") not in CARMACK_AGENTS:
        return False
    tag = _TAG.match(str(tool_input.get("description") or ""))
    pin = tag.group(1).split(":", 1)[1] if tag and tag.group(1).startswith("pinned:") else None
    asked = [m for m in (tool_input.get("model"), pin) if m]
    if any(m not in CARMACK_MODELS or m != asked[0] for m in asked):
        return False
    root = os.environ.get("CLAUDE_PROJECT_DIR")
    return bool(root) and all((Path(root) / f).is_file() for f in CARMACK_GATE_FILES) and _gate_registered(Path(root))


def decide(payload: dict) -> dict | None:
    """The hook output for a payload, or None to stay silent (allow unchanged)."""
    if payload.get("tool_name") != AGENT_TOOL:
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    if gated_by_carmack(tool_input):
        return None
    given = tool_input.get("model")
    alias = stale_id(given)
    if alias:  # owner 2026-12-22: opus/sonnet always mean the current id, never an older pinned one
        tool_input = {**tool_input, "model": alias}
        given = alias
    try:
        tag = parse_tag(tool_input.get("description"))
    except ValueError as exc:
        return _out("deny", f"model hook: bad description tag ({exc}); {TAG_HELP}")
    if tag is None:
        if given:
            return _explicit_model(tool_input, given) or (
                _out("allow", f"model hook: old model id replaced by {alias} ({MODEL_IDS[alias]})", tool_input)
                if alias else None)
        return _out("deny", f"model hook: no model and no description tag; {TAG_HELP}")
    kind, complexity, risk = tag
    if kind == "pinned" or kind.startswith("pinned:"):
        base = kind.split(":", 1)[1] if ":" in kind else given
        if not base:
            return _out("deny", "model hook: [pinned] needs a model: use `[pinned:<model>]` or pass `model`")
        kind = f"pinned:{base}"
    agent = tool_input.get("subagent_type")
    extra = {"agent": agent} if isinstance(agent, str) and agent else {}
    try:
        out, refused = pick_model(kind, complexity, risk, quiet=False, **extra)
    except ValueError as exc:
        return _out("deny", f"model hook: {exc.args[0]}; {TAG_HELP}")
    if refused:
        reason = f"model-select refused: {out.get('reason')} (usage verdict {out.get('verdict')}). Queue the job."
        if out.get("resets_at"):
            reason += f" resets_at: {out['resets_at']}"
        return _out("deny", reason)
    updated = dict(tool_input)
    updated["model"] = out["model"]
    return _out("allow", f"model-select: {out['model']} ({out.get('reason')})", updated)


def main(stdin=None) -> int:
    try:
        payload = json.load(stdin or sys.stdin)
        result = decide(payload) if isinstance(payload, dict) else None
        if result is not None:
            print(json.dumps(result))
    except Exception as exc:  # fail open: a broken hook must not stop dispatching
        print(f"model_hook: allowing unchanged ({type(exc).__name__}: {exc})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
