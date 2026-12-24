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
applies; `subagent_type` is passed as the agent name, which economy reads for opus pins. A topic-agent or
spot-checker call that Carmack's own model gate judges keeps its model (`gated_by_carmack`); only a refusal of the
picker, such as the usage stop, denies it.

Python: a headless run starts this file with whatever `python3` its PATH has, on macOS 3.9, and Cimcime needs 3.11.
So this file must parse and start on 3.9 (stdlib only until `_load`); it then runs itself again on a newer Python.

Failure: the call goes ahead unchanged (a broken hook must not stop dispatching), but never silently: the caller and
the user get a message, stderr gets a line, and `model-hook-errors.log` gets a row that `cimcime doctor` warns about.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

MIN_PYTHON = (3, 11)
LOAD_ERROR = None  # why Cimcime could not be imported; main() reports it
if sys.version_info >= MIN_PYTHON:
    if __name__ == "__main__":  # a bare script uses its own checkout, never another installed cimcime
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    try:
        from cimcime.cli import pick_model
        from cimcime.model_selector import WRITTEN_MARK
        from cimcime.models import MODEL_IDS, family, stale_id
    except Exception as exc:  # noqa: BLE001 - a half-updated checkout must be reported, not end in a traceback
        LOAD_ERROR = exc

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


def _as_alias(model: object) -> object:
    """A full id of a model the gate can approve, old or current, is judged as its alias."""
    fam = family(model)
    return fam if fam in CARMACK_MODELS and str(model).lower().startswith("claude-") else model


def gated_by_carmack(tool_input: dict) -> bool:
    """Is this a call that Carmack's gate judges? All three must hold: the agent is one of the gate's two, the model
    it asks for is one the gate can approve, and the session's project (CLAUDE_PROJECT_DIR, which Claude Code sets for
    every hook) has the gate's files and registers it. The agent name alone proves nothing: any project can have a
    `topic-agent`. The gate runs in parallel with this hook, so its answer is not visible here; its deny still wins."""
    if tool_input.get("subagent_type") not in CARMACK_AGENTS:
        return False
    description = str(tool_input.get("description") or "")
    tag = _TAG.match(description)
    words = tag.group(1).split() if tag else []
    pin = None
    if words and words[0].startswith("pinned:"):
        try:
            parse_tag(description)
        except ValueError:
            return False  # decide() refuses a tag it cannot read
        pin = words[0].split(":", 1)[1]
    asked = [_as_alias(m) for m in (tool_input.get("model"), pin) if m]
    if any(m not in CARMACK_MODELS or m != asked[0] for m in asked):
        return False
    root = os.environ.get("CLAUDE_PROJECT_DIR")
    return bool(root) and all((Path(root) / f).is_file() for f in CARMACK_GATE_FILES) and _gate_registered(Path(root))


def _refusal(out: dict) -> dict:
    reason = f"model-select refused: {out.get('reason')} (usage verdict {out.get('verdict')}). Queue the job."
    if out.get("resets_at"):
        reason += f" resets_at: {out['resets_at']}"
    return _out("deny", reason)


def _gated_call(tool_input: dict) -> dict | None:
    """A call that Carmack's gate judges: ask the picker as for a pin, take its refusal, never its model."""
    try:
        tag = parse_tag(tool_input.get("description")) or ("", "med", "low")
    except ValueError:
        tag = ("", "med", "low")
    pin = tag[0].split(":", 1)[1] if tag[0].startswith("pinned:") else None
    out, refused = pick_model(f"pinned:{_as_alias(tool_input.get('model') or pin or CARMACK_MODELS[0])}", tag[1], tag[2],
                              quiet=False, agent=tool_input["subagent_type"])
    return _refusal(out) if refused else None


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
    replaced = f"model hook: old model id replaced by {alias} ({MODEL_IDS[alias]})" if alias else None
    if gated_by_carmack(tool_input):  # an old id still becomes its alias: the tier stays the same
        return _gated_call(tool_input) or (_out("allow", replaced, tool_input) if alias else None)
    try:
        tag = parse_tag(tool_input.get("description"))
    except ValueError as exc:
        return _out("deny", f"model hook: bad description tag ({exc}); {TAG_HELP}")
    if tag is None:
        if given:
            return _explicit_model(tool_input, given) or (
                _out("allow", replaced, tool_input) if alias else None)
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
        return _refusal(out)
    updated = dict(tool_input)
    updated["model"] = out["model"]
    if out["model"] == "fable" and isinstance(updated.get("prompt"), str):
        updated["prompt"] += _fable_brief()
    return _out("allow", f"model-select: {out['model']} ({out.get('reason')})", updated)


ERROR_LOG_MAX_BYTES = 200_000


def error_log() -> Path:
    """Not the state dir's hooks.log: the compaction check reads the last row there as a compaction result."""
    state = (os.environ.get("CIMCIME_HOOK_LOG_DIR") or os.environ.get("CIMCIME_STATE_DIR")
             or Path.home() / ".local" / "state" / "cimcime")
    return Path(state) / "model-hook-errors.log"


def report_failure(reason: str) -> int:
    """The hook could not do its job: let the call go ahead unchanged and say so everywhere someone looks."""
    text = (f"Cimcime model hook failed ({reason}). This Agent call went ahead unchanged: no model was picked and the "
            "usage stop was not checked. Run `cimcime doctor`.")
    print(f"model_hook: allowing unchanged ({reason})", file=sys.stderr)
    try:
        path = error_log()
        path.parent.mkdir(parents=True, exist_ok=True)
        full = path.exists() and path.stat().st_size > ERROR_LOG_MAX_BYTES
        with path.open("w" if full else "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "detail": reason[:300]}) + "\n")
    except (OSError, RuntimeError) as exc:
        print(f"model_hook: cannot write its error log ({exc})", file=sys.stderr)
    print(json.dumps({"systemMessage": text,
                      "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}))
    return 0


def python_candidates():
    """Where a Python 3.11+ may be, best first, without trusting PATH: this checkout's venv, the `uv tool install`
    of cimcime, the usual names on PATH and in the usual folders, then the Pythons uv manages."""
    env, home, windows = os.environ, Path.home(), os.name == "nt"
    in_venv = Path("Scripts/python.exe" if windows else "bin/python")

    def folder_in(name):  # a relative value would mean the current folder: ignored
        value = env.get(name)
        return Path(value) if value and Path(value).is_absolute() else None

    if windows:
        roaming = Path(env.get("APPDATA") or home / "AppData" / "Roaming") / "uv"
        uv_data = [roaming, roaming / "data"]
    else:
        uv_data = [(folder_in("XDG_DATA_HOME") or home / ".local" / "share") / "uv"]
    yield Path(__file__).resolve().parents[2] / ".venv" / in_venv
    tool_dir, python_dir = folder_in("UV_TOOL_DIR"), folder_in("UV_PYTHON_INSTALL_DIR")
    for tools in ([tool_dir] if tool_dir else [d / "tools" for d in uv_data]):
        yield tools / "cimcime" / in_venv
    # An empty or relative PATH entry means the current folder, which may be somebody else's project.
    folders = [Path(d) for d in env.get("PATH", "").split(os.pathsep) if Path(d).is_absolute()]
    folders += [home / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    for name in ("python3", "python3.14", "python3.13", "python3.12", "python3.11", "python"):
        for folder in folders:
            yield folder / (name + ".exe" if windows else name)
    managed = [python_dir] if python_dir else [d / "python" for d in uv_data]
    for folder in managed:
        yield from sorted(folder.glob("cpython-3.*/" + ("python.exe" if windows else "bin/python3")), reverse=True)


def is_new_enough(python: Path) -> bool:
    """Start it and ask: a file with that name may be old, broken or the Microsoft Store placeholder."""
    if not python.is_file():
        return False
    try:
        code = f"import sys; sys.exit(sys.version_info < {MIN_PYTHON})"
        return subprocess.run([str(python), "-I", "-c", code], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def relaunch() -> int:
    """Run this file again on a Python that can import Cimcime, with the same stdin."""
    data = sys.stdin.buffer.read()
    python = next((p for p in python_candidates() if is_new_enough(p)), None)
    if python is None:
        return report_failure(f"no Python 3.11 or newer found; started with {sys.version.split()[0]} at {sys.executable}")
    res = subprocess.run([str(python), "-I", str(Path(__file__).resolve())], input=data, capture_output=True)
    sys.stderr.buffer.write(res.stderr)
    if res.returncode != 0:
        return report_failure(f"{python} ended with exit code {res.returncode}")
    sys.stdout.buffer.write(res.stdout)
    return 0


def main(stdin=None) -> int:
    if LOAD_ERROR is not None:
        return report_failure(f"cannot import Cimcime: {type(LOAD_ERROR).__name__}: {LOAD_ERROR}")
    try:
        # bytes, not text: JSON is UTF-8, the console encoding of Windows is not
        payload = json.loads((stdin or sys.stdin.buffer).read())
        result = decide(payload) if isinstance(payload, dict) else None
    except Exception as exc:  # noqa: BLE001
        return report_failure(f"{type(exc).__name__}: {exc}")
    if result is not None:
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    try:
        code = main() if sys.version_info >= MIN_PYTHON else relaunch()
    except Exception as error:  # noqa: BLE001
        code = report_failure(f"{type(error).__name__}: {error}")
    sys.exit(code)
