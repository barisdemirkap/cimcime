#!/usr/bin/env python3
"""Claude Code PreToolUse hook on the `Agent` tool: picks the model automatically.

Description convention (the first thing in the Agent `description`):
  `[kind complexity risk] Title`  e.g. `[edit high low] Fix the parser`; complexity (low|med|high|very_high)
                                  and risk (low|high) are optional and default to med / low.
                                  An optional last word `written` declares that the output is a written result
                                  (no build, test or render): `[architecture high high written] Title`. Fable
                                  needs it, except for decision, review and self_review; without it: opus.
  `[pinned]` / `[pinned:<model>]` for an agent pinned to a model (steps down a tier from the watch threshold);
                                  bare `[pinned]` uses the `model` the caller passed.
The hook runs the existing picker (`cimcime.cli.pick_model`, the same logic as `cimcime model-select`) and
sets `model` through hookSpecificOutput.updatedInput. A refusal denies with the reason (and resets_at when
the worker cap is the cause) so the caller queues the job. No tag and no model: deny, telling the caller to
add the tag. No tag but an explicit model: allow unchanged, except an explicit Fable: denied, asking for a tag
that says what the job is, or opus while `[models] fable` is off. A Fable job gets FABLE_BRIEF added to its
prompt, so the agent is held to what the tag declared. An explicit old opus/sonnet id (`claude-opus-5-5`) becomes its alias, which resolves
to the current id (cimcime.models.MODEL_IDS, owner 2026-12-22). The active profile (`cimcime profile show`)
applies; `subagent_type` is passed as the agent name, which economy reads for opus pins. Internal errors fail open (allow) and are logged on stderr.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

try:
    from cimcime.cli import pick_model
    from cimcime.model_selector import WRITTEN_MARK
    from cimcime.models import MODEL_IDS, family, stale_id
except ImportError:  # run as a bare script, package not installed
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from cimcime.cli import pick_model
    from cimcime.model_selector import WRITTEN_MARK
    from cimcime.models import MODEL_IDS, family, stale_id

AGENT_TOOL = "Agent"
_TAG = re.compile(r"^\s*\[([^\]]*)\]")
COMPLEXITY = ("low", "med", "high", "very_high")
RISK = ("low", "high")
TAG_HELP = ("add a tag at the start of the Agent description: `[kind complexity risk] Title` "
            "(e.g. `[edit med low] Fix parser`; kinds: translation lookup formatting edit tests planning review "
            "security decision architecture design data_model complex_problem self_review), or "
            "`[pinned:<model>]` for a pinned agent, or pass an explicit `model`; add `written` as the last word "
            "when the output is only a written result (Fable needs it)")
FABLE_HELP = ("model hook: Fable is only for a job whose output is a written result (no build, test or render). "
              "Say so in the tag: `[decision c r] Title`, `[self_review c r] Title` for a review of opus-built "
              "work, or `[kind c r written] Title`. If the job also builds, split it: the written decision on "
              "Fable, the rest as its own job (`[edit c r]`), or pass `model: opus`")
FABLE_BRIEF = ("\n\n[model hook] This job runs on Fable because it was dispatched as decision-only: the output is a "
               "written result. Do not build, run test suites, render, install or wait for anything. If the job "
               "needs that, write the decision, list the remaining work for a separate Opus or Sonnet job, and "
               "finish.")


def parse_tag(description: object) -> tuple[str, str, str] | None:
    """(kind, complexity, risk) from the description's leading [..] tag, or None when there is no tag.
    Raises ValueError for a tag that cannot be understood."""
    if not isinstance(description, str):
        return None
    m = _TAG.match(description)
    if not m:
        return None
    parts = m.group(1).split()
    if len(parts) > 1 and parts[-1] == WRITTEN_MARK:
        parts.pop()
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


def is_written(description: object) -> bool:
    """Does the leading tag end with the word `written` (after a kind)?"""
    m = _TAG.match(description) if isinstance(description, str) else None
    parts = m.group(1).split() if m else []
    return len(parts) > 1 and parts[-1] == WRITTEN_MARK


def _fable_brief() -> str:
    """FABLE_BRIEF plus the token budget. An agent cannot see its raw tokens, so the budget is also given in tool
    calls: Fable jobs of 2026-12-22 used about 100k raw tokens per call. Never raises."""
    try:
        from cimcime.job_log import DEFAULT_FABLE_BUDGET, fable_budget

        budget = fable_budget()[0]
    except Exception:  # noqa: BLE001 - a broken setting must not change the dispatch
        budget = None
    if not budget:
        return FABLE_BRIEF
    try:
        millions = f"{budget / 1e6:g}"
    except OverflowError:  # too large for a float
        budget = DEFAULT_FABLE_BUDGET
        millions = f"{budget / 1e6:g}"
    return FABLE_BRIEF + (f" Budget: {millions}M raw tokens, about {max(1, budget // 100_000)} tool calls; "
                          "near it, write down what you have and finish.")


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
    """An explicit model with no tag passes unchanged, except Fable: opus while `[models] fable` is off (owner
    m3326), else denied, because nothing says the job is decision-only (owner 2026-12-22). Denied rather than
    turned into opus: it may be the review of opus-built work, which must not land on opus unnoticed."""
    if family(given) != "fable":
        return None
    if not _fable_enabled():
        updated = dict(tool_input)
        updated["model"] = "opus"
        return _out("allow", "model hook: Fable is off ([models] fable = false); using opus", updated)
    return _out("deny", FABLE_HELP)


def decide(payload: dict) -> dict | None:
    """The hook output for a payload, or None to stay silent (allow unchanged)."""
    if payload.get("tool_name") != AGENT_TOOL:
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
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
    extra: dict = {"agent": agent} if isinstance(agent, str) and agent else {}
    if is_written(tool_input.get("description")):
        extra["written"] = True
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
    if out["model"] == "fable" and isinstance(updated.get("prompt"), str):
        updated["prompt"] += _fable_brief()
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
