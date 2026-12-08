"""Model profiles v1 (owner 2026-12-08): `cimcime profile show|set`.

Three built-in profiles, economy / balanced / max; balanced is today's behaviour and the default. A profile
only changes the picker's base tier and bump (model_selector.PROFILE_KIND_TIER, bumps), economy's opus pins
(model_selector.resolve_pin) and the board mode (council.decide_mode). Floors, the Fable switch, the usage
verdict and the worker cap are never changed by a profile. Resolution: config.active_profile.

Rule (owner): switching to max needs --owner-approved; economy and balanced may be set by Cimcime freely.
Every successful set writes <data_dir>/profile.json and one decision-log row.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime

from cimcime import config
from cimcime.config import PROFILE_ENV_VAR, active_profile, fable_setting
from cimcime.model_selector import (
    ECONOMY_KEEPS_OPUS,
    FABLE_KINDS,
    FLOOR_KINDS,
    KIND_TIER,
    PROFILES,
    base_tier,
    resolve_pin,
)


def knobs(profile: str) -> dict:
    """The effective values of every v1 knob under a profile."""
    from cimcime import council

    pins = {agent: resolve_pin(model, agent, profile) for agent, model in council.PINS.items()}
    pins["ranker"] = resolve_pin(council.RANKER_PIN, "ranker", profile)
    fable_on, _ = fable_setting()
    return {
        "kind_tier": {kind: base_tier(kind, profile) for kind in KIND_TIER},
        "bump": "risk high only" if profile == "economy" else "complexity high/very_high or risk high",
        "floors": f"{', '.join(FLOOR_KINDS + FABLE_KINDS)}: at least opus",
        "pins": pins,
        "opus_pins": (f"stepped down to sonnet except {', '.join(ECONOMY_KEEPS_OPUS)}" if profile == "economy"
                      else "as pinned"),
        "board_mode": ("single unless --owner-asked" if profile == "economy"
                       else f"council allowed, {council.COUNCILS_PER_DAY_BY_PROFILE[profile]}/day"),
        "fable": f"{'on' if fable_on else 'off'} ([models] fable / CIMCIME_FABLE; no profile changes it)",
        "usage_and_cap": "usage verdict and worker daily cap apply after the profile, unchanged",
    }


def cmd_show(_: argparse.Namespace) -> int:
    name, source, warning = active_profile()
    out = {"profile": name, "source": source, "knobs": knobs(name)}
    if warning:
        out["warning"] = warning
        print(f"warning: {warning}", file=sys.stderr)
    path = config.profile_state_path()
    try:
        out["state"] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    except (OSError, ValueError):
        out["state"] = "unreadable"
    print(json.dumps(out))
    return 0


def cmd_set(a: argparse.Namespace) -> int:
    reason = (a.reason or "").strip()
    approved = (a.owner_approved or "").strip() or None
    if not reason:
        print(json.dumps({"error": "--reason is empty"}))
        return 2
    if a.name == "max" and not approved:
        msg = "switching to max needs the owner's approval: pass --owner-approved \"<message ref>\""
        print(f"refused: {msg}", file=sys.stderr)
        print(json.dumps({"refused": True, "reason": msg}))
        return 1
    state = {"name": a.name, "set_at": datetime.now(UTC).isoformat(timespec="seconds"),
             "reason": reason, "owner_approved": approved}
    path = config.profile_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

    from cimcime import followthrough
    from cimcime.decision_log import DecisionLog

    rationale = reason + (f" (owner approved: {approved})" if approved else "")
    followthrough.log_decision(DecisionLog(), None, "cimcime", f"profile -> {a.name}", rationale)
    out = {"set": True, "profile": a.name, "path": str(path), "state": state}
    env = os.environ.get(PROFILE_ENV_VAR)
    if env:
        # Board F4 (2026-12-08): the active profile must not silently differ from what was set.
        warning = f"{PROFILE_ENV_VAR}={env} is set and overrides profile.json: the active profile is not {a.name}"
        out["warning"] = warning
        print(f"warning: {warning}", file=sys.stderr)
    print(json.dumps(out))
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cimcime profile", description="Model profiles (economy/balanced/max)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="active profile, its source and the effective knob values")
    s = sub.add_parser("set", help="write <data_dir>/profile.json and log the decision")
    s.add_argument("name", choices=PROFILES)
    s.add_argument("--reason", required=True)
    s.add_argument("--owner-approved", default=None, help="message reference; required for max")
    return p


def run(argv: list[str]) -> int:
    a = _parser().parse_args(argv)
    return {"show": cmd_show, "set": cmd_set}[a.cmd](a)
