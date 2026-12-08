"""Board council helper (ADR-0024): `cimcime council`.

Runs everything in a board review that should not cost model tokens or depend on a model's care: the
usage gate, one model-picker call per dispatch, the label shuffle and ranker draw, the role-word scrub,
the stage-2 packet, the evidence checks, the rank arithmetic and the token count. The `board` agent calls
it through Bash; the agents only write findings, rankings and the verdict.

Commands: start, brief, ingest, rank, finish, status, abandon. Each prints one JSON object on stdout
(`rank` and `finish` print plain text for the verdict). Exit codes as `model-select`: 0 ok, 1 refused by
a rule, 2 invalid input (`{"error": ...}`).

State lives in ``<state_dir>/council/<run_id>/``. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from cimcime import worker_meter
from cimcime.model_selector import DEFAULT_PROFILE, VERDICTS, select_model

PERSONAS = ("board-ceo", "board-cto", "board-cfo", "board-cpo", "board-investor")
PINS = {"board": "opus", "board-cto": "opus", "board-investor": "opus",
        "board-ceo": "sonnet", "board-cfo": "sonnet", "board-cpo": "sonnet"}
RANKER_PIN = "sonnet"
READS = {"board-cto": 3, "board-investor": 2, "board-ceo": 0, "board-cfo": 0, "board-cpo": 0}
BUDGET = {"board-ceo": 11_500, "board-cfo": 11_500, "board-cpo": 11_500, "board-cto": 16_000,
          "board-investor": 14_500, "ranker": 10_500, "board:council": 27_500, "board:single": 26_000}
HARD_STOP = 130_000
STAGE2_GATE = 70_000
DECISION_MAX_CHARS = 10_000
RANKERS = 3
COUNCILS_PER_DAY = 3
# Profiles v1: economy runs single unless the owner asked; max allows more councils a day (balanced = today).
COUNCILS_PER_DAY_BY_PROFILE = {"economy": COUNCILS_PER_DAY, "balanced": COUNCILS_PER_DAY, "max": 5}
PLAN_TTL_S = 900
BUSY_S = 2700
LABELS = "ABCDE"

MAX_FINDINGS = 5
MAX_WORDS = 300
SHORT_NAME = {"board-ceo": "CEO", "board-cto": "CTO", "board-cfo": "CFO", "board-cpo": "CPO",
              "board-investor": "Investor"}
CLOSED = ("finished", "abandoned")
HIDDEN_UNTIL_FINISHED = ("labels", "rankers")

ROLE_WORDS = ("CEO", "CTO", "CFO", "CPO", "investor", "investors", "board-ceo", "board-cto", "board-cfo",
              "board-cpo", "board-investor", "chief executive", "chief technology officer",
              "chief technical officer", "chief financial officer", "chief product officer")
_ROLE_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in sorted(ROLE_WORDS, key=len, reverse=True))
    + r")\b", re.IGNORECASE)

_SECTION_RE = re.compile(r"^===\s*(\S+)\s*===\s*$")
# `1. Claim:`, also bolded as `**1. Claim:**` or `1. **Claim:**`; the bold markers are consumed.
_FINDING_RE = re.compile(r"^\s*\**(\d+)\.\s*\**\s*Claim:\**")
_RANKING_RE = re.compile(r"^FINAL RANKING:\s*[A-E](\s*>\s*[A-E])*\s*$")
_ID = r"[A-E]\.\d+"
_CITED_RE = re.compile(rf"\b{_ID}\b")


class InputError(Exception):
    """Invalid input: exit 2 with {"error": ...}."""


# --- state ---------------------------------------------------------------------------------------------

def council_dir() -> Path:
    from cimcime import workqueue

    return workqueue.state_dir() / "council"


def _run_dir(run_id: str) -> Path:
    if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{4}", run_id or ""):
        raise InputError(f"no such run: {run_id}")
    return council_dir() / run_id


def _write_private(path: Path, text: str) -> None:
    """Write 0600, atomically (temp file plus os.replace)."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(path, 0o600)


def save_state(state: dict) -> None:
    _write_private(_run_dir(state["run_id"]) / "state.json", json.dumps(state, indent=2, ensure_ascii=False))


def load_state(run_id: str) -> dict:
    path = _run_dir(run_id) / "state.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise InputError(f"no such run: {run_id}") from None


def _all_runs() -> list[dict]:
    root = council_dir()
    out = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        try:
            st = json.loads((d / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and isinstance(st.get("run_id"), str):
            out.append(st)  # anything else is not a run of ours and must not block every future start
    return out


def _new_run_dir(now: float) -> tuple[str, Path]:
    root = council_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%d-%H%M%S")
    while True:
        run_id = f"{stamp}-{secrets.token_hex(2)}"
        d = root / run_id
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:
            continue
        os.chmod(d, 0o700)
        (d / "answers").mkdir(mode=0o700)
        return run_id, d


def _day_start(now: float) -> float:
    d = datetime.fromtimestamp(now, timezone.utc)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def planned_tokens(state: dict) -> int:
    return sum(p["budget"] for p in state.get("plan", []))


# --- mode and plan --------------------------------------------------------------------------------------

def decide_mode(requested: str, verdict: str, cap_reached: bool, councils_today: int, owner_asked: bool,
                profile: str = DEFAULT_PROFILE) -> dict:
    """{"refused": bool, "reason", "mode" (when not refused), "single_allowed" (when refused)}. Pure.
    The profile only narrows the mode after every usage refusal (economy: single unless owner_asked)."""
    b = select_model(f"pinned:{PINS['board']}", "high", "low", verdict, profile=profile, agent="board")
    if b.refused:
        return {"refused": True, "reason": b.reason, "single_allowed": False}
    if requested == "single":
        return {"refused": False, "mode": "single", "reason": "requested"}
    g = select_model("review", "high", "low", verdict, worker_cap_reached=cap_reached, profile=profile)
    if g.refused:
        return {"refused": True, "reason": g.reason, "single_allowed": True}
    if verdict != "normal":
        return {"refused": False, "mode": "single", "reason": "usage-watch"}
    if profile == "economy" and not owner_asked:
        return {"refused": False, "mode": "single", "reason": "profile-economy"}
    if councils_today >= COUNCILS_PER_DAY_BY_PROFILE[profile] and not owner_asked:
        return {"refused": False, "mode": "single", "reason": "council-daily-count"}
    return {"refused": False, "mode": "council", "reason": "normal"}


def build_plan(mode: str, verdict: str, cap_reached: bool,
               profile: str = DEFAULT_PROFILE) -> tuple[list[dict], str | None]:
    """One picker call per dispatch. Returns (plan, refusal reason or None). The profile reaches the pins
    only through select_model (model_selector.resolve_pin), the same path as the model hook."""
    calls = [(3, "board", f"pinned:{PINS['board']}", "high", "board:council" if mode == "council" else "board:single")]
    calls += [(1, a, f"pinned:{PINS[a]}", "med", a) for a in PERSONAS]
    if mode == "council":
        calls += [(2, "ranker", f"pinned:{RANKER_PIN}", "med", "ranker")] * RANKERS
    plan = []
    for stage, agent, kind, complexity, budget in calls:
        sel = select_model(kind, complexity, "low", verdict, worker_cap_reached=cap_reached, profile=profile,
                           agent=agent)
        if sel.refused:
            return [], sel.reason
        plan.append({"stage": stage, "agent": agent, "model": sel.model, "reason": sel.reason,
                     "budget": BUDGET[budget]})
    return plan, None


def _parse_header(text: str) -> tuple[list[str] | None, str | None]:
    roots = full = None
    for line in text.splitlines():
        s = line.strip()
        if roots is None and s.startswith("Repo roots:"):
            roots = [p.strip() for p in s[len("Repo roots:"):].split(",") if p.strip()]
        elif full is None and s.startswith("Full document:"):
            full = s[len("Full document:"):].strip()
    return roots, full


def _default_root() -> str:
    try:
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip():
            return str(Path(r.stdout.strip()).resolve())
    except (OSError, subprocess.SubprocessError):
        pass
    return str(Path.cwd().resolve())


def _read_decision(path_arg: str) -> tuple[Path, str]:
    path = Path(path_arg).expanduser()
    try:
        text = path.read_bytes().decode("utf-8")
    except OSError:
        raise InputError(f"decision file not found or unreadable: {path_arg}") from None
    except UnicodeDecodeError:
        raise InputError(f"decision file is not UTF-8: {path_arg}") from None
    return path.resolve(), text


def _cap() -> dict | None:
    """Read the worker cap exactly as the model-select CLI does: never blocks on a failure."""
    try:
        cap = worker_meter.cap_status()
    except Exception as exc:  # noqa: BLE001 - cap_status never raises by contract; belt and braces
        cap = {"cap": None, "used": None, "reached": None,
               "error": f"worker meter failed ({type(exc).__name__}): cap unknown, nothing refused"}
    if cap and cap.get("error"):
        print(f"warning: {cap['error']}", file=sys.stderr)
    return cap


def _original(run_id: str, runs: list[dict]) -> str:
    """The run a chain of re-runs started from."""
    by_id = {st["run_id"]: st for st in runs}
    seen = set()
    while run_id not in seen and (parent := (by_id.get(run_id) or {}).get("rerun_of")):
        seen.add(run_id)
        run_id = parent
    return run_id


def cmd_start(a: argparse.Namespace) -> int:
    now = time.time()
    # 1. input
    decision_path, text = _read_decision(a.decision_file)
    if len(text) > DECISION_MAX_CHARS:
        raise InputError(f"decision-file-too-long: {len(text)} chars, limit {DECISION_MAX_CHARS}; "
                         "cut it to a decision brief")
    if not (a.title or "").strip():
        raise InputError("--title is empty")
    roots, full = _parse_header(text)
    if roots is None:
        roots = [_default_root()]
    else:
        if not roots:
            raise InputError("Repo roots: line names no path")
        for r in roots:
            if not Path(r).is_absolute() or not Path(r).is_dir():
                raise InputError(f"repo root is not an existing absolute directory: {r}")
        roots = [str(Path(r).resolve()) for r in roots]
    if full is not None:
        if not full or not Path(full).is_absolute() or not Path(full).exists():
            raise InputError(f"full document is not an existing absolute path: {full}")
        full = str(Path(full).resolve())

    # 2. busy lock
    runs = _all_runs()
    for st in runs:
        if st.get("status") in CLOSED:
            continue
        if now - float(st.get("started_at") or 0) > BUSY_S:
            st["status"] = "abandoned"
            save_state(st)
        else:
            return _out({"refused": True, "reason": f"council-busy: run {st['run_id']} is open",
                         "single_allowed": False}, 1)

    # 3. re-run limit
    if a.rerun_of:
        ids = {st.get("run_id") for st in runs}
        if a.rerun_of not in ids:
            raise InputError(f"no such run: {a.rerun_of}")
        # One re-run per decision. An abandoned run never reviewed anything, so it does not use up the re-run.
        root = _original(a.rerun_of, runs)
        repeated = any(st.get("rerun_of") and st.get("status") != "abandoned" and _original(st["run_id"], runs) == root
                       for st in runs)
        if repeated and not a.owner_asked:
            return _out({"refused": True, "reason": "rerun-limit: one re-run per decision",
                         "single_allowed": False}, 1)

    # 4. mode
    verdict = a.verdict
    if verdict is None:
        from cimcime import usage_guard

        verdict = usage_guard.check().get("verdict")
    if verdict not in VERDICTS:
        verdict = "unknown"
    cap = _cap()
    cap_reached = bool(cap and cap.get("reached"))
    day0 = _day_start(now)
    councils_today = sum(1 for st in _all_runs() if st.get("mode") == "council"
                         and st.get("status") != "abandoned" and float(st.get("started_at") or 0) >= day0)
    from cimcime.config import active_profile

    profile, _, profile_warning = active_profile()
    if profile_warning:
        print(f"warning: {profile_warning}", file=sys.stderr)
    m = decide_mode(a.mode, verdict, cap_reached, councils_today, a.owner_asked, profile)
    if m["refused"]:
        out = {"refused": True, "reason": m["reason"], "verdict": verdict, "single_allowed": m["single_allowed"]}
        if m["reason"].startswith(worker_meter.CAP_REASON) and cap and cap.get("resets_at"):
            out["resets_at"], out["resets_at_epoch"] = cap["resets_at"], cap["resets_at_epoch"]
        return _out(out, 1)

    # 5. plan
    plan, refusal = build_plan(m["mode"], verdict, cap_reached, profile)
    if refusal:
        return _out({"refused": True, "reason": refusal, "verdict": verdict, "single_allowed": False}, 1)

    # 6. draws
    rng = random.SystemRandom()
    order = list(PERSONAS)
    rng.shuffle(order)
    labels = dict(zip(order, LABELS))
    rankers = rng.sample(PERSONAS, RANKERS)

    # 7. state
    run_id, _ = _new_run_dir(now)
    state = {
        "run_id": run_id, "title": a.title.strip(), "decision_file": str(decision_path), "repo_roots": roots,
        "full_document": full, "mode": m["mode"], "mode_reason": m["reason"], "verdict": verdict,
        "profile": profile, "started_at": now, "rerun_of": a.rerun_of, "owner_asked": bool(a.owner_asked), "plan": plan,
        "labels": labels, "rankers": rankers, "status": "started", "briefed_at": None, "ingested_at": None,
        "ranked_at": None, "finished_at": None, "valid": [], "failed": [], "scrubbed": 0, "truncated": [],
        "checks": {}, "sweep": {}, "next": None, "next_reason": None, "ranked": False, "aggregate": [],
    }
    save_state(state)
    board = next(p for p in plan if p["agent"] == "board")
    return _out({"run": run_id, "mode": m["mode"], "mode_reason": m["reason"], "verdict": verdict,
                 "profile": profile, "board_model": board["model"], "planned_tokens": planned_tokens(state), "refused": False}, 0)


# --- brief ---------------------------------------------------------------------------------------------

def _read_line(agent: str) -> str:
    n = READS[agent]
    return "You have no further Read calls." if n == 0 else f"You have {n} further Read calls, each at most 150 lines."


def _plan_model(state: dict, agent: str) -> str | None:
    return next((p["model"] for p in state["plan"] if p["agent"] == agent), None)


def cmd_brief(a: argparse.Namespace) -> int:
    state = load_state(a.run)
    if state.get("status") != "started":
        raise InputError(f"run {a.run} is {state.get('status')}, not started")
    if time.time() - float(state["started_at"]) > PLAN_TTL_S:
        # Close the stale run so it does not hold the busy lock: Cimcime starts again at once.
        state["status"] = "abandoned"
        save_state(state)
        return _out({"refused": True, "reason": "plan-stale"}, 1)
    state["status"], state["briefed_at"] = "briefed", time.time()
    save_state(state)
    run = state["run_id"]
    stage1 = [{"agent": ag, "model": _plan_model(state, ag),
               "prompt": f"Board review {run}, stage 1. Decision file: {state['decision_file']}. "
                         f"{_read_line(ag)} Answer in your stage 1 format."} for ag in PERSONAS]
    return _out({"run": run, "mode": state["mode"], "decision_file": state["decision_file"],
                 "full_document": state["full_document"], "repo_roots": state["repo_roots"], "stage1": stage1}, 0)


# --- ingest --------------------------------------------------------------------------------------------

def parse_sections(text: str, allowed: tuple[str, ...] = PERSONAS) -> dict[str, str]:
    """`=== <agent> ===` sections. Unknown or repeated agent names are invalid input."""
    out: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        m = _SECTION_RE.match(line.strip())
        if m:
            current = m.group(1)
            if current not in allowed:
                raise InputError(f"unknown agent: {current}")
            if current in out:
                raise InputError(f"agent given twice: {current}")
            out[current] = []
        elif current is not None:
            out[current].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def split_sweep(text: str) -> tuple[str, str | None]:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "SWEEP:":
            return "\n".join(lines[:i]).rstrip(), "\n".join(lines[i:]).strip()
    return text, None


def parse_findings(text: str) -> list[str] | None:
    """Raw finding chunks; [] for a NO FINDINGS answer; None when the answer is unusable."""
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if first.startswith("NO FINDINGS:"):
        return []
    chunks: list[list[str]] = []
    for line in text.splitlines():
        if _FINDING_RE.match(line):
            chunks.append([line])
        elif chunks:
            chunks[-1].append(line)
    return ["\n".join(c).strip() for c in chunks] or None


def _words(text: str) -> int:
    return len(text.split())


def _cut_words(text: str, n: int) -> str:
    matches = list(re.finditer(r"\S+", text))
    return text if len(matches) <= n else text[:matches[n - 1].end()]


def cap_findings(findings: list[str]) -> tuple[list[str], bool, int]:
    """(kept, cut, dropped). Keep the first 5, then drop whole findings from the end until at most 300
    words; `dropped` counts every finding left out. A single finding over the limit is cut to 300 words
    rather than dropped, so a usable answer is never emptied."""
    kept = findings[:MAX_FINDINGS]
    cut = len(findings) > MAX_FINDINGS
    while len(kept) > 1 and _words("\n".join(kept)) > MAX_WORDS:
        kept.pop()
        cut = True
    if kept and _words(kept[0]) > MAX_WORDS:
        kept[0] = _cut_words(kept[0], MAX_WORDS)
        cut = True
    return kept, cut, len(findings) - len(kept)


def scrub(text: str) -> tuple[str, int]:
    return _ROLE_RE.subn("[role]", text)


def _evidence_span(lines: list[str]) -> tuple[int, int] | None:
    """(first, last) line index of the Evidence part of a finding, or None."""
    start = next((i for i, ln in enumerate(lines) if ln.strip().startswith("Evidence:")), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("Requested change:")),
               len(lines))
    last = end - 1
    while last > start and not lines[last].strip():
        last -= 1
    return start, last


def format_finding(raw: str, fid: str, results: list[str]) -> str:
    lines = raw.splitlines()
    lines[0] = _FINDING_RE.sub(f"{fid} Claim:", lines[0], count=1).strip()
    lines = [lines[0]] + ["    " + ln.strip() for ln in lines[1:] if ln.strip()]
    note = f" [check: {'; '.join(results)}]"
    span = _evidence_span(lines)
    if span is None:
        lines[0] += note
    else:
        lines[span[1]] += note
    return "\n".join(lines)


def evidence_text(raw: str) -> str:
    lines = raw.splitlines()
    span = _evidence_span(lines)
    if span is None:
        return ""
    return "\n".join(lines[span[0]:span[1] + 1]).strip()[len("Evidence:"):]


def cmd_ingest(a: argparse.Namespace) -> int:
    state = load_state(a.run)
    if state.get("status") != "briefed":
        raise InputError(f"run {a.run} is {state.get('status')}, not briefed")
    answers = parse_sections(sys.stdin.read())
    try:
        decision_text = Path(state["decision_file"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise InputError(f"decision file no longer readable: {state['decision_file']}") from None
    roots = [Path(r) for r in state["repo_roots"]]
    extra = [Path(state["decision_file"])] + ([Path(state["full_document"])] if state.get("full_document") else [])
    git_cache: dict = {}
    labels = state["labels"]
    rdir = _run_dir(state["run_id"])
    valid, failed, truncated, scrubbed, checks, sweep, blocks = [], [], [], 0, {}, {}, {}
    dropped: dict[str, int] = {}
    for agent in PERSONAS:
        text = answers.get(agent, "")
        body, sw = split_sweep(text)
        if sw is not None:
            sweep[agent] = sw
        findings = parse_findings(body) if body.strip() else None
        if findings is None:
            failed.append(agent)
            continue
        label = labels[agent]
        if not findings:
            line, n = scrub(next(ln.strip() for ln in body.splitlines() if ln.strip()))
            scrubbed += n
            blocks[label] = line
        else:
            findings, cut, n_dropped = cap_findings(findings)
            if cut:
                truncated.append(agent)
            if n_dropped:
                dropped[agent] = n_dropped
            parts = []
            for i, raw in enumerate(findings, 1):
                fid = f"{label}.{i}"
                # Check the evidence as written: a correct quote or path may contain a role word. Only what
                # the rankers see is scrubbed.
                checks[fid] = check_evidence(evidence_text(raw), decision_text, roots, extra, _cache=git_cache)
                clean, n = scrub(raw)
                scrubbed += n
                parts.append(format_finding(clean, fid, checks[fid]))
            blocks[label] = "\n\n".join(parts)
        _write_private(rdir / "answers" / f"{label}.md", blocks[label] + "\n")
        valid.append(agent)

    state.update(valid=valid, failed=failed, truncated=truncated, dropped=dropped, scrubbed=scrubbed,
                 checks=checks, sweep=sweep)
    tokens = None
    if len(valid) < 3:
        nxt, reason = "fail", "stage1-incomplete"
    elif state["mode"] == "single":
        nxt, reason = "synthesize", state["mode_reason"]
    elif len(valid) < 4:
        nxt, reason = "synthesize", "stage1-incomplete"
    else:
        measured = review_tokens(state, time.time())
        s1 = measured.get("stage1") or {}
        if s1.get("dispatches") == len(valid) and s1.get("dispatch") is not None:
            tokens = s1["dispatch"]
        if tokens is not None and tokens > STAGE2_GATE:
            nxt, reason = "synthesize", "stage1-over-budget"
        else:
            nxt, reason = "rank", "normal"
            present = sorted(labels[ag] for ag in valid)
            _write_private(rdir / "packet.md", build_packet(
                state["run_id"], present, blocks, {labels[ag]: n for ag, n in dropped.items()}))
    state["next"], state["next_reason"] = nxt, reason
    state["ingested_at"] = time.time()
    if nxt == "fail":
        state["status"], state["finished_at"] = "finished", state["ingested_at"]
    else:
        state["status"] = "ingested"
    save_state(state)

    counts = {"ok": 0, "failed": 0, "unverified": 0, "untagged": 0}
    for results in checks.values():
        for r in results:
            if r == "ok":
                counts["ok"] += 1
            elif r in ("unverified", "not checked"):
                counts["unverified"] += 1
            elif r == "untagged":
                counts["untagged"] += 1
            else:
                counts["failed"] += 1
    out = {"run": state["run_id"], "valid": valid, "failed": failed,
           "labels": {ag: labels[ag] for ag in valid}, "truncated": truncated, "dropped": dropped,
           "ids": sorted(checks), "scrubbed": scrubbed,
           "checks": {fid: bad for fid, rs in checks.items() if (bad := [r for r in rs if r != "ok"])},
           "check_counts": counts, "sweep_present": "board-cto" in sweep,
           "stage1_dispatch_tokens": tokens, "next": nxt, "next_reason": reason}
    if nxt == "rank":
        models = [p["model"] for p in state["plan"] if p["stage"] == 2]
        prompt = (f"Board review {state['run_id']}, stage 2. Packet: {rdir / 'packet.md'}. "
                  f"Decision file (do not open): {state['decision_file']}. Answer in your stage 2 format.")
        out["stage2"] = [{"agent": r, "model": models[i], "prompt": prompt} for i, r in enumerate(state["rankers"])]
    return _out(out, 0)


def build_packet(run_id: str, present: list[str], blocks: dict[str, str], dropped: dict[str, int]) -> str:
    """`dropped` is keyed by label: findings the length cap left out, counted under their answer."""
    head = (f"# Board review {run_id}: stage 2 packet\n"
            f"Answers to rank: {', '.join(present)}.\n"
            "A note like [check: ok] or [check: quote not in file] after an Evidence line is the result of a\n"
            "mechanical check of that evidence. [check: unverified] means the author did not check it.\n"
            "Findings dropped by the length cap (5 findings, 300 words per answer) are counted under their\n"
            "answer; rank only what is shown.\n")

    def note(lb: str) -> str:
        n = dropped.get(lb)
        return f"\n[{n} more finding{'s' if n != 1 else ''} dropped by the length cap, not shown]" if n else ""

    return head + "".join(f"\n## Answer {lb}\n{blocks[lb]}{note(lb)}\n" for lb in present)


# --- evidence checks -----------------------------------------------------------------------------------

_DOC_RE = re.compile(r"DOC:\s*[\"“]([^\"”]*)[\"”]")
_COMMIT_RE = re.compile(r"CITE:\s*`?commit\s+([0-9a-fA-F]{7,40})\b")
_CITE_RE = re.compile(r"CITE:\s*`?(?!commit\s)([^\s`]+?):(\d+)(?:-(\d+))?(?![\d])")
_NOTFOUND_RE = re.compile(r"NOT FOUND:\s*[`\"']?([^\s`\"',;]+)")
_UNVERIFIED_RE = re.compile(r"UNVERIFIED:")


_QUOTE_FOLD = str.maketrans({"“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
                             "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
                             "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
                             "―": "-", "−": "-", "`": None, "*": None})
# `_` or `~` only as emphasis markers, at a word edge: `check_no_erase` keeps its underscores.
_EMPHASIS_RE = re.compile(r"(?<!\w)[_~]+|[_~]+(?!\w)")


def _norm(s: str) -> str:
    """Compare a quote with the decision file as text, not as markdown (A10: a backticked commit hash made a
    true quote fail). Drops inline-code backticks and emphasis markers, folds curly quotes and dashes to
    ASCII, collapses whitespace and case. Every word and punctuation mark must still match, in order."""
    s = _EMPHASIS_RE.sub("", s.translate(_QUOTE_FOLD))
    return " ".join(s.split()).casefold()


def _line_count(path: Path) -> int:
    n, last = 0, b""
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            n += chunk.count(b"\n")
            last = chunk[-1:]
    return n + (1 if last and last != b"\n" else 0)


def _inside(p: Path, roots: list[Path]) -> bool:
    return any(p.is_relative_to(r) for r in roots)


def _check_cite(raw: str, last_line: int, roots: list[Path], extra: list[Path]) -> str:
    rroots = [r.resolve() for r in roots]
    rextra = [e.resolve() for e in extra]
    p = Path(raw)
    if p.is_absolute():
        target = p.resolve()
        if not (_inside(target, rroots) or target in rextra):
            return "cite outside roots"
        candidates = [target]
    else:
        candidates = []
        for r in rroots:
            target = (r / p).resolve()
            if not target.is_relative_to(r):
                return "cite outside roots"
            candidates.append(target)
    target = next((c for c in candidates if c.is_file()), None)
    if target is None:
        return "cite file missing"
    try:
        return "ok" if _line_count(target) >= last_line else "cite line out of range"
    except OSError:
        return "cite file missing"


def _git(root: Path, args: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def _check_commit(sha: str, roots: list[Path]) -> str:
    unchecked = False
    for r in roots:
        res = _git(r, ["cat-file", "-e", f"{sha}^{{commit}}"], 5)
        if res is not None and res.returncode == 0:
            return "ok"
        if res is None or b"not a valid object" not in (res.stderr or b"").lower():
            unchecked = True  # not a repo, no such directory, git missing or timed out
    return "not checked" if unchecked else "commit missing"


def _tracked(root: Path, cache: dict) -> list[str] | None:
    if root not in cache:
        res = _git(root, ["ls-files", "-z"], 10)
        cache[root] = (None if res is None or res.returncode != 0
                       else [f for f in res.stdout.decode("utf-8", "replace").split("\0") if f])
    return cache[root]


def _check_not_found(name: str, roots: list[Path], cache: dict) -> str:
    base = Path(name.replace("\\", "/")).name
    unchecked = False
    for r in roots:
        files = _tracked(r, cache)
        if files is None:
            unchecked = True
            continue
        hit = next((f for f in files if Path(f).name == base), None)
        if hit:
            return f"exists: {r.name}/{hit}"
    return "not checked" if unchecked else "ok"


def check_evidence(text: str, decision_text: str, roots: list[Path], extra_files: list[Path],
                   _cache: dict | None = None) -> list[str]:
    """One result per evidence tag, in order of appearance; ["untagged"] when there is none."""
    cache = {} if _cache is None else _cache
    roots = [Path(r) for r in roots]
    extra = [Path(e) for e in extra_files]
    found: list[tuple[int, str]] = []
    doc = _norm(decision_text)
    for m in _DOC_RE.finditer(text):
        found.append((m.start(), "ok" if _norm(m.group(1)) and _norm(m.group(1)) in doc else "quote not in file"))
    for m in _COMMIT_RE.finditer(text):
        found.append((m.start(), _check_commit(m.group(1), roots)))
    for m in _CITE_RE.finditer(text):
        found.append((m.start(), _check_cite(m.group(1), int(m.group(3) or m.group(2)), roots, extra)))
    for m in _NOTFOUND_RE.finditer(text):
        found.append((m.start(), _check_not_found(m.group(1), roots, cache)))
    for m in _UNVERIFIED_RE.finditer(text):
        found.append((m.start(), "unverified"))
    return [r for _, r in sorted(found)] or ["untagged"]


# --- rank ----------------------------------------------------------------------------------------------

def parse_ranking(text: str, present: list[str]) -> dict | None:
    lines = [ln.strip() for ln in text.splitlines()]
    final = next((ln for ln in lines if ln.startswith("FINAL RANKING:")), None)
    if final is None or not _RANKING_RE.match(final):
        return None
    order = re.findall(r"[A-E]", final[len("FINAL RANKING:"):])
    if len(order) != len(set(order)) or sorted(order) != sorted(present):
        return None
    strongest = next((m.group(1) for ln in lines if (m := re.match(rf"^STRONGEST:\s*({_ID})\b", ln))), None)
    doubts = []
    for ln in lines:
        m = re.match(rf"^DOUBT:\s*({_ID})\s*[-–—]\s*(.+)$", ln)
        if m and len(doubts) < 3:
            doubts.append(f"{m.group(1)} - {m.group(2).strip()}")
    missed = next((ln[len("MISSED:"):].strip() for ln in lines if ln.startswith("MISSED:")), None)
    if missed is not None and (not missed or missed.lower().rstrip(".") == "none"):
        missed = None
    return {"order": order, "strongest": strongest, "doubts": doubts, "missed": missed}


def aggregate(rankings: dict[str, dict], labels: dict[str, str], present: list[str]) -> list[dict]:
    ranks: dict[str, list[int]] = {lb: [] for lb in present}
    for ranker, r in rankings.items():
        own = labels.get(ranker)
        for pos, lb in enumerate([lb for lb in r["order"] if lb != own], 1):
            ranks[lb].append(pos)
    rows = [{"label": lb, "ranks": rs, "average": round(sum(rs) / len(rs), 2) if rs else None}
            for lb, rs in ranks.items()]
    return sorted(rows, key=lambda x: (x["average"] is None, x["average"] or 0, x["label"]))


def cmd_rank(a: argparse.Namespace) -> int:
    state = load_state(a.run)
    if state.get("status") != "ingested" or state.get("next") != "rank":
        raise InputError(f"run {a.run} is not waiting for rankings")
    sections = parse_sections(sys.stdin.read())
    labels = state["labels"]
    present = sorted(labels[ag] for ag in state["valid"])
    rankings = {}
    for r in state["rankers"]:
        parsed = parse_ranking(sections.get(r, ""), present)
        if parsed is not None:
            rankings[r] = parsed
    agg = aggregate(rankings, labels, present)
    ranked = len(rankings) >= 2
    now = time.time()
    state.update(status="ranked", ranked_at=now, ranked=ranked, aggregate=agg,
                 ranked_reason=None if ranked else "stage2-incomplete")
    save_state(state)
    _write_private(_run_dir(state["run_id"]) / "rankings.json", json.dumps(rankings, indent=2, ensure_ascii=False))

    out = [f"RANKED: yes ({len(rankings)} rankers)" if ranked else "RANKED: no (stage2-incomplete)"]
    if ranked:
        out += ["| Label | Ranks received | Average |", "|---|---|---|"]
        out += [f"| {row['label']} | {', '.join(map(str, row['ranks'])) or '-'} | "
                f"{'-' if row['average'] is None else format(row['average'], '.2f')} |" for row in agg]
    votes: dict[str, int] = {}
    for r in rankings.values():
        if r["strongest"]:
            votes[r["strongest"]] = votes.get(r["strongest"], 0) + 1
    strongest = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))
    out.append("STRONGEST: " + (", ".join(f"{fid} ({n})" for fid, n in strongest) or "none"))
    doubts = [d for r in rankings.values() for d in r["doubts"]]
    out += [f"DOUBT: {d}" for d in doubts] or ["DOUBT: none"]
    missed = [r["missed"] for r in rankings.values() if r["missed"]]
    out += [f"MISSED: {m}" for m in missed] or ["MISSED: none"]
    print("\n".join(out))
    return 0


# --- finish, status, abandon ---------------------------------------------------------------------------

def _num(v) -> str:
    return "unknown" if v is None else str(v)


def cited_ids(text: str) -> list[str]:
    return sorted(set(_CITED_RE.findall(text)))


def cmd_finish(a: argparse.Namespace) -> int:
    state = load_state(a.run)
    if state.get("status") not in ("ingested", "ranked"):
        raise InputError(f"run {a.run} is {state.get('status')}, not ingested or ranked")
    draft = sys.stdin.read()
    if not draft.strip():
        raise InputError("no verdict draft on stdin")
    # The verdict may cite only findings ingest kept: a finding the cap dropped was never ranked or checked
    # (A10). Refuse and keep the run open, so the board drops those ids and runs finish again.
    unknown = [fid for fid in cited_ids(draft) if fid not in state.get("checks", {})]
    if unknown:
        return _out({"refused": True, "reason": "verdict-cites-unknown-findings", "ids": unknown}, 1)
    now = time.time()
    state["status"], state["finished_at"] = "finished", now
    save_state(state)
    stage2_ran = bool(state.get("ranked_at"))
    rows = ["| Label | Persona | Model | Stage 2 ranker |", "|---|---|---|---|"]
    for agent, label in sorted(state["labels"].items(), key=lambda kv: kv[1]):
        ranker = "yes" if stage2_ran and agent in state["rankers"] else "no"
        rows.append(f"| {label} | {SHORT_NAME[agent]} | {_plan_model(state, agent)} | {ranker} |")
    if state.get("ranked"):
        mode = f"council ({state['mode_reason']})"
    else:
        mode = f"single pass ({state.get('ranked_reason') or state.get('next_reason') or state['mode_reason']})"
    t = review_tokens(state, now)
    rows.append(f"Mode: {mode}")
    rows.append(f"Tokens: stage 1 {_num((t.get('stage1') or {}).get('dispatch'))}, "
                f"stage 2 {_num((t.get('stage2') or {}).get('dispatch'))}, "
                f"board so far {_num((t.get('board') or {}).get('dispatch'))}; "
                f"planned {planned_tokens(state)}; hard stop {HARD_STOP}")
    dropped = {state["labels"][ag]: n for ag, n in (state.get("dropped") or {}).items()}
    rows.append("Dropped by the stage-1 cap: " + (
        ", ".join(f"{lb} {dropped[lb]}" for lb in sorted(dropped))
        + f" ({sum(dropped.values())} findings, not ranked or checked)" if dropped else "none"))
    print("\n".join(rows))
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    run_id = a.run
    if run_id is None:
        runs = _all_runs()
        if not runs:
            raise InputError("no council runs")
        run_id = runs[-1]["run_id"]
    state = load_state(run_id)
    out = {k: v for k, v in state.items()
           if state.get("status") == "finished" or k not in HIDDEN_UNTIL_FINISHED}
    out["planned_tokens"] = planned_tokens(state)
    out["tokens"] = review_tokens(state, time.time())
    out["over_budget"] = out["tokens"].get("over_budget")
    return _out(out, 0)


def cmd_abandon(a: argparse.Namespace) -> int:
    state = load_state(a.run)
    if state.get("status") != "finished":
        state["status"] = "abandoned"
        save_state(state)
    return _out({"run": state["run_id"], "status": state["status"]}, 0)


# --- token measurement ---------------------------------------------------------------------------------

def _group() -> dict:
    return {"dispatch": 0, "metered": 0, "dispatches": 0}


def review_tokens(state: dict, now: float) -> dict:
    """Dispatch tokens (last call of each dispatch, summed) and metered tokens (every call, ADR-0023) per
    stage, from this review's subagent transcripts. Never raises: on a failure every measured number is null."""
    planned = planned_tokens(state) if state.get("plan") else None
    try:
        started = float(state["started_at"])
        ingested = state.get("ingested_at")
        groups = {"stage1": _group(), "stage2": _group(), "board": _group()}
        boards = []
        for f in worker_meter.project_files(worker_meter.transcript_root(), since=started, subagents_only=True):
            calls = sorted(worker_meter.load_calls([f]), key=lambda c: c["t"])
            if not calls or calls[0]["t"] < started:
                continue
            agent, first = calls[0]["agent"], calls[0]["t"]
            if agent in PERSONAS:
                g = "stage1" if ingested is None or first < float(ingested) else "stage2"
            elif agent == "board":
                boards.append((first, calls))
                continue
            else:
                continue
            _add(groups[g], calls)
        if boards:
            _add(groups["board"], min(boards, key=lambda b: b[0])[1])
        dispatch = sum(g["dispatch"] for g in groups.values())
        metered = sum(g["metered"] for g in groups.values())
        return {**groups, "dispatch_total": dispatch, "metered_total": metered, "planned": planned,
                "hard_stop": HARD_STOP, "over_budget": dispatch > HARD_STOP}
    except Exception as exc:  # noqa: BLE001 - metering never blocks a review (ADR-0023)
        null = {"dispatch": None, "metered": None, "dispatches": None}
        return {"stage1": dict(null), "stage2": dict(null), "board": dict(null), "dispatch_total": None,
                "metered_total": None, "planned": planned, "hard_stop": HARD_STOP, "over_budget": None,
                "error": f"{type(exc).__name__}: {exc}"}


def _add(group: dict, calls: list[dict]) -> None:
    group["dispatch"] += worker_meter.total(calls[-1])
    group["metered"] += sum(worker_meter.total(c) for c in calls)
    group["dispatches"] += 1


# --- CLI -----------------------------------------------------------------------------------------------

def _out(obj: dict, code: int) -> int:
    print(json.dumps(obj))
    return code


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cimcime council", description="Board council helper (ADR-0024)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="gate the review, pick every model, draw labels and rankers")
    s.add_argument("--decision-file", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--mode", choices=("auto", "single"), default="auto")
    s.add_argument("--rerun-of", default=None)
    s.add_argument("--owner-asked", action="store_true")
    s.add_argument("--verdict", choices=VERDICTS, default=None, help="for tests; default: the live usage-check verdict")
    for name, helptext in (("brief", "stage-1 dispatch lines"), ("ingest", "stage-1 answers on stdin"),
                           ("rank", "stage-2 rankings on stdin"), ("finish", "close the run, print the label map"),
                           ("abandon", "close an unfinished run")):
        sub.add_parser(name, help=helptext).add_argument("run")
    sub.add_parser("status", help="state and tokens of a run (default: the newest)").add_argument("run", nargs="?")
    return p


COMMANDS = {"start": cmd_start, "brief": cmd_brief, "ingest": cmd_ingest, "rank": cmd_rank,
            "finish": cmd_finish, "status": cmd_status, "abandon": cmd_abandon}


def run(argv: list[str]) -> int:
    try:
        a = _parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    try:
        return COMMANDS[a.cmd](a)
    except InputError as exc:
        return _out({"error": str(exc)}, 2)
    except Exception as exc:  # noqa: BLE001 - a crash is not a refusal: exit 2, never 1 (board.md reads 1 as a rule)
        msg = f"unexpected {type(exc).__name__} in council {a.cmd}: {exc}"
        print(f"council: error: {msg}", file=sys.stderr)
        return _out({"error": msg}, 2)
