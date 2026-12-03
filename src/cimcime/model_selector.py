"""Model selector v0: pick a model alias for a task. Pure, stdlib-only.

Deliberately free of Cimcime imports so it can be lifted into Medici's router.
See docs/model-selector.md.
"""
from __future__ import annotations

from dataclasses import dataclass

TIERS = ("haiku", "sonnet", "opus")
COMPLEXITY = ("low", "med", "high", "very_high")
RISK = ("low", "high")
VERDICTS = ("normal", "watch", "defer", "stop_dev", "unknown")

KIND_TIER = {
    "translation": "haiku", "lookup": "haiku", "formatting": "haiku",
    "edit": "sonnet", "tests": "sonnet",
    "planning": "opus", "review": "opus", "architecture": "opus", "security": "opus",
}


@dataclass(frozen=True)
class Selection:
    model: str | None  # haiku | sonnet | opus | fable, or None when refused
    reason: str
    refused: bool = False


def select_model(kind: str, complexity: str, risk: str, verdict: str) -> Selection:
    if complexity not in COMPLEXITY:
        raise ValueError(f"complexity must be one of {COMPLEXITY}, got {complexity!r}")
    if risk not in RISK:
        raise ValueError(f"risk must be one of {RISK}, got {risk!r}")
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")

    if kind.startswith("pinned:"):
        # Owner m2336: an agent pinned to a model steps down one tier from the watch threshold on
        # (fable -> opus -> sonnet -> haiku); below it the pinned model is used as is.
        ladder = ("haiku", "sonnet", "opus", "fable")
        pinned = kind.split(":", 1)[1]
        if pinned not in ladder:
            raise ValueError(f"pinned model must be one of {ladder}, got {pinned!r}")
        if verdict in ("defer", "stop_dev"):
            if complexity in ("high", "very_high"):
                return Selection(None, f"usage verdict {verdict}: large dispatch ({complexity}) refused", True)
            return Selection("haiku", f"usage verdict {verdict}: small task capped at haiku")
        if verdict == "normal":
            return Selection(pinned, f"pinned {pinned}, usage normal")
        lower = ladder[max(0, ladder.index(pinned) - 1)]
        return Selection(lower, f"pinned {pinned} -> {lower}: usage verdict {verdict} (one tier down, owner m2336)")

    notes: list[str] = []
    large = complexity in ("high", "very_high")
    if kind == "decision":
        # Owner m2278: every decision is made with the strongest model; never below opus.
        if verdict in ("defer", "stop_dev"):
            return Selection(None, f"usage verdict {verdict}: decision deferred", True)
        if verdict == "normal":
            return Selection("fable", "decision -> fable (owner m2278), usage normal")
        return Selection("opus", f"decision -> opus: usage verdict {verdict}, fable disallowed")
    if verdict in ("defer", "stop_dev"):
        if large:
            return Selection(None, f"usage verdict {verdict}: large dispatch ({complexity}) refused", True)
        return Selection("haiku", f"usage verdict {verdict}: small task capped at haiku", False)

    tier = KIND_TIER.get(kind)
    if tier is None:
        tier = "sonnet"
        notes.append(f"unknown kind {kind!r}, defaulted to sonnet")
    else:
        notes.append(f"{kind} -> {tier}")
    idx = TIERS.index(tier)

    if (large or risk == "high") and idx < 2:
        idx += 1
        notes.append(f"bumped one tier (complexity {complexity}, risk {risk})")

    if verdict in ("watch", "unknown"):
        if verdict == "unknown":
            notes.append("usage verdict unknown, treated as watch")
        else:
            notes.append("usage verdict watch")
        if idx > 0:
            idx -= 1
            notes.append("downgraded one tier, fable disallowed")
        return Selection(TIERS[idx], "; ".join(notes))

    if complexity == "very_high" and idx == 2:
        notes.append("very_high complexity and usage normal: fable")
        return Selection("fable", "; ".join(notes))
    return Selection(TIERS[idx], "; ".join(notes))
