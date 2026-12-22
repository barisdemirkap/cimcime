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
    "planning": "opus", "review": "opus", "security": "opus",
}

# Owner msg 975: at stop_dev (weekly >= usage_guard.DEFER_PCT) no new dev agents; only work needed to answer messages runs.
SMALL_OK_AT_STOP_DEV = ("translation", "lookup", "formatting")
LADDER = ("haiku", "sonnet", "opus", "fable")


# Owner m2278 + m2338: decisions, architecture, data/model structure design, complex problem solving and
# reviews of Cimcime's own work go to Fable (Opus from the watch threshold on); never below Opus.
FABLE_KINDS = ("decision", "architecture", "design", "data_model", "complex_problem", "self_review")

# Owner 2026-12-22: Fable only for a job whose output is a written result (no build, test or render); measured
# that night, four such jobs cost 1.2-2.4M raw tokens each and four mixed ones 6.8-21.8M. These kinds name a
# written result by themselves (so does any review, i.e. built_by given); every other way to Fable needs the
# caller to declare it (written=True, the `written` word in the dispatch tag), else it is opus.
WRITTEN_KINDS = ("decision", "review", "self_review")
WRITTEN_MARK = "written"
NOT_WRITTEN_NOTE = ("not declared `written` (output is a written result, no build/test/render): fable not used; "
                    "to use it, split the written decision into its own job")

# Profiles v1 (owner 2026-12-08): change only the base tier, the complexity bump and opus pins, before the
# usage verdict and the worker cap run, so every refusal is the same in every profile. balanced = no change.
PROFILES = ("economy", "balanced", "max")
DEFAULT_PROFILE = "balanced"
PROFILE_KIND_TIER = {
    "economy": {"planning": "sonnet"},  # risk high still bumps it back to opus
    "balanced": {},
    "max": {"lookup": "sonnet", "formatting": "sonnet"},  # edit/tests already reach opus at high risk/complexity
}
# Never lowered by a profile: at least opus as the base tier (the usage verdict may still step them down).
FLOOR_KINDS = ("security", "review")
# Economy steps opus pins down to sonnet, except these agents (board chairman, security/architecture lens).
ECONOMY_KEEPS_OPUS = ("board", "board-cto")


def check_profile(profile: str) -> None:
    if profile not in PROFILES:
        raise ValueError(f"profile must be one of {PROFILES}, got {profile!r}")


def base_tier(kind: str, profile: str = DEFAULT_PROFILE) -> str | None:
    """The table kind's base tier under a profile (None for an unknown kind). Floors hold in every profile."""
    tier = PROFILE_KIND_TIER[profile].get(kind, KIND_TIER.get(kind))
    if tier is not None and kind in FLOOR_KINDS and TIERS.index(tier) < TIERS.index("opus"):
        tier = "opus"
    return tier


def bumps(complexity: str, risk: str, profile: str = DEFAULT_PROFILE) -> bool:
    """Bump one tier? Economy only for risk high; the other profiles also for complexity high/very_high."""
    if profile == "economy":
        return risk == "high"
    return complexity in ("high", "very_high") or risk == "high"


def resolve_pin(pinned: str, agent: str | None = None, profile: str = DEFAULT_PROFILE) -> str:
    """The one place a profile changes a pin (model hook and council both go through select_model)."""
    if profile == "economy" and pinned == "opus" and agent not in ECONOMY_KEEPS_OPUS:
        return "sonnet"
    return pinned


@dataclass(frozen=True)
class Selection:
    model: str | None  # haiku | sonnet | opus | fable, or None when refused
    reason: str
    refused: bool = False


# ADR-0023: once the daily worker token cap is reached, every non-pinned kind outside these is refused
# (reason starts with WORKER_CAP_REASON) so the caller queues it; message work keeps running.
WORKER_CAP_REASON = "worker-daily-cap"


FABLE_OFF_NOTE = "fable off ([models] fable = false, owner m3198)"


def select_model(kind: str, complexity: str, risk: str, verdict: str, built_by: str | None = None,
                 worker_cap_reached: bool = False, fable_enabled: bool = True, profile: str = DEFAULT_PROFILE,
                 agent: str | None = None, written: bool = False) -> Selection:
    """written: the caller declares that the job's output is a written result (WRITTEN_KINDS); without it a pick
    that would be fable follows the fable-off rules below, with its own note.
    built_by: the model that built the work under review; the result never equals it (a reviewer is
    not the builder). self_review defaults it to opus, the model the Cimcime session runs on (m2334).
    worker_cap_reached: the caller's daily worker token cap is used up (ADR-0023); off by default.
    fable_enabled: False (owner m3198, token optimization) never returns fable: what would be fable is opus,
    and with usage normal a review of opus-built work stays on opus when no other allowed tier exists
    (not refused; from watch on it is still refused as before).
    profile: economy | balanced | max (balanced = the rules above unchanged); applied before the verdict and
    the cap. agent: the dispatched agent's name, only read for economy's opus pins (ECONOMY_KEEPS_OPUS)."""
    check_profile(profile)
    sel = _select_model(kind, complexity, risk, verdict, built_by, fable_enabled, profile, agent, written)
    if worker_cap_reached and not sel.refused and not kind.startswith("pinned:") and kind not in SMALL_OK_AT_STOP_DEV:
        return Selection(None, f"{WORKER_CAP_REASON}: daily worker token cap reached ({kind} refused): queue it", True)
    return sel


def _select_model(kind: str, complexity: str, risk: str, verdict: str, built_by: str | None,
                  fable_enabled: bool = True, profile: str = DEFAULT_PROFILE, agent: str | None = None,
                  written: bool = False) -> Selection:
    if built_by is None and kind == "self_review":
        built_by = "opus"
    if built_by is not None and built_by not in LADDER:
        raise ValueError(f"built_by must be one of {LADDER}, got {built_by!r}")
    sel = _select(kind, complexity, risk, verdict, profile, agent)
    fable_ok = fable_enabled and (written or built_by is not None or kind in WRITTEN_KINDS)
    no_fable = NOT_WRITTEN_NOTE if fable_enabled else FABLE_OFF_NOTE
    if not fable_ok and sel.model == "fable":
        sel = Selection("opus", f"{sel.reason}; {no_fable}: opus")
    if sel.refused or built_by is None or sel.model != built_by:
        return sel
    i = LADDER.index(sel.model)
    # Step away from the builder: up first while usage is normal, otherwise down first; never fable outside
    # normal, never below opus for the Fable kinds.
    order = (i + 1, i - 1) if verdict == "normal" else (i - 1, i + 1)
    floor = LADDER.index("opus") if kind in FABLE_KINDS else 0
    for j in order:
        if not floor <= j < len(LADDER) or (LADDER[j] == "fable" and (verdict != "normal" or not fable_ok)):
            continue
        return Selection(LADDER[j], f"{sel.reason}; {sel.model} built it, reviewer moved to {LADDER[j]}")
    if not fable_ok and verdict == "normal":
        return Selection(sel.model, f"{sel.reason}; {no_fable}: no other allowed tier, stays on {sel.model} "
                                    f"(same tier as the builder)")
    return Selection(None, f"{sel.reason}; built by {built_by}, no other allowed tier under usage verdict "
                           f"{verdict}: refused, queue it", True)


def _select(kind: str, complexity: str, risk: str, verdict: str, profile: str = DEFAULT_PROFILE,
            agent: str | None = None) -> Selection:
    if complexity not in COMPLEXITY:
        raise ValueError(f"complexity must be one of {COMPLEXITY}, got {complexity!r}")
    if risk not in RISK:
        raise ValueError(f"risk must be one of {RISK}, got {risk!r}")
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")

    large = complexity in ("high", "very_high")
    if verdict == "unknown" and large:
        # cimcime.md usage-data rule: stale data means the limit is unknown; no large job until a fresh reading.
        return Selection(None, "usage verdict unknown (data stale): large dispatch refused until a fresh reading", True)

    if kind.startswith("pinned:"):
        # Owner m2336: an agent pinned to a model steps down one tier from the watch threshold on
        # (fable -> opus -> sonnet -> haiku); below it the pinned model is used as is.
        ladder = LADDER
        pinned = kind.split(":", 1)[1]
        if pinned not in ladder:
            raise ValueError(f"pinned model must be one of {ladder}, got {pinned!r}")
        if verdict == "stop_dev" and complexity != "low":
            return Selection(None, f"usage verdict stop_dev: no new dev agents (pinned {pinned}, {complexity}); "
                                   "only --complexity low (e.g. the translator) runs", True)
        if verdict in ("defer", "stop_dev"):
            if complexity in ("high", "very_high"):
                return Selection(None, f"usage verdict {verdict}: large dispatch ({complexity}) refused", True)
            return Selection("haiku", f"usage verdict {verdict}: small task capped at haiku")
        # The profile changes the pin only after the refusals and the haiku cap, so those match in every profile.
        resolved = resolve_pin(pinned, agent, profile)
        if resolved != pinned:
            pinned_note = f"pinned {pinned} -> {resolved} (profile {profile})"
            pinned = resolved
        else:
            pinned_note = f"pinned {pinned}"
        if verdict == "normal":
            return Selection(pinned, f"{pinned_note}, usage normal")
        lower = ladder[max(0, ladder.index(pinned) - 1)]
        return Selection(lower, f"{pinned_note} -> {lower}: usage verdict {verdict} (one tier down, owner m2336)")

    notes: list[str] = []
    if kind in FABLE_KINDS:
        # Owner m2278/m2338: these kinds use the strongest model; never below opus.
        if verdict in ("defer", "stop_dev"):
            return Selection(None, f"usage verdict {verdict}: {kind} deferred", True)
        if verdict == "normal":
            return Selection("fable", f"{kind} -> fable (owner m2278/m2338), usage normal")
        return Selection("opus", f"{kind} -> opus: usage verdict {verdict}, fable disallowed")
    tier = base_tier(kind, profile)
    if tier is None:
        raise ValueError(f"kind must be one of {sorted(KIND_TIER) + list(FABLE_KINDS)} or pinned:<model>, got {kind!r}")
    if verdict == "stop_dev" and kind not in SMALL_OK_AT_STOP_DEV:
        return Selection(None, f"usage verdict stop_dev: no new dev agents ({kind} refused)", True)
    if verdict in ("defer", "stop_dev"):
        if large:
            return Selection(None, f"usage verdict {verdict}: large dispatch ({complexity}) refused", True)
        return Selection("haiku", f"usage verdict {verdict}: small task capped at haiku", False)

    notes.append(f"{kind} -> {tier}" + (f" (profile {profile})" if tier != KIND_TIER[kind] else ""))
    idx = TIERS.index(tier)

    if bumps(complexity, risk, profile) and idx < 2:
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
