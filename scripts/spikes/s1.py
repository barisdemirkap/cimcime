"""Spike S1 of the memory plan: does `claude --autocompact N` compact where we expect, cleanly, with a
background agent running across it? Re-run after every Claude Code upgrade (docs/memory.md).

The session is started the way the service starts it: the argv comes from `cimcime.service.Spec` in
mode "compact" (`--agent`, `--settings` with the three compaction hooks, `--append-system-prompt`,
`--model`, `--autocompact`, positional prompt last) inside a pty, with two differences that keep the
live service out of it: no `--channels` and the Telegram plugin off (`channels=False`), and the agent
is a scratch `spike` agent instead of `cimcime`. All cimcime state (hooks.log, memory.db, config) goes
to a scratch root through CIMCIME_* overrides. Variables inherited from a driving Claude Code session
(CLAUDE_CODE_CHILD_SESSION and friends) are stripped, as launchd starts the unit with a clean
environment; with them the spike session wrote no transcript (phase 0).

usage:
  uv run python scripts/spikes/s1.py run --root DIR [--hard-tokens 190000] [--intended 150000]
  uv run python scripts/spikes/s1.py analyze --root DIR [--intended 150000]

`run` prepares DIR, drives the session until `--compactions` compactions have happened and the
background agent has delivered (or a guard stops it), then writes DIR/summary.json. `analyze` re-reads
DIR's transcript and hook log. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OFFSET = 40_000  # measured in phase 0: --autocompact N fires at about N - 40k
TOLERANCE = 20_000  # pass rule: fires within 20k of the intended point
NEXT_CALL_MAX = 60_000  # pass rule: context on the first call after a compaction (owner m3214 raised 50k -> 60k)
LOOP_MIN_CALLS = 2  # fewer main calls than this between two compactions = compaction loop
# What a compaction keeps: the last round of tool calls verbatim, plus up to a few recently read files
# re-attached. Run 1 (one round of 20 parallel 6 KB Reads kept whole, 62k tokens) and run 2 (three
# `cat`-read 8 KB files re-attached, about 20k tokens) measured the harness, not Claude Code. Live, the
# crossing round is one small result (main session, 590 results, 2026-12-07: p50 0.45 KB, p90 2.6 KB,
# p99 14 KB; the 3 live compactions kept 2 messages of 1.5-2.8 KB and re-attached 2-3 files of 2-21 KB).
# Growing to 150k with live-size rounds takes hundreds of calls, so each cycle has one LARGE round, sized
# by the driver from the current context to stop about 15k under the threshold, then SMALL rounds of one
# p99-size result, one of which crosses it. Output comes from `grep -n`, not `cat`/Read, so the files
# are not re-attached as "recently read" (the size of that re-attachment is the session's own business).
SMALL_SIZE = 14_000  # bytes per small file: live p99
LARGE_SIZE = 14_000  # bytes per large-round file
TOKENS_PER_FILE = 6_200  # one 14 KB file as `grep -n` output (run 3: 14 files = 87k tokens)
READY_PROMPT = "Reply with the single word READY and end your turn."
SPIKE_AGENT = ("---\nname: spike\ndescription: Memory spike S1 session. Not the live service.\n---\n"
               "You are a test session for a context-compaction experiment. Follow the user's steps exactly.\n")
CODE_WORD = "BLUE-HERON-42"


# ---------------------------------------------------------------- prepare

def prepare(root: Path, n_small: int, n_big: int, n_pages: int) -> None:
    work = root / "work"
    for d in (work / "small", work / "big", work / "slow", work / ".claude" / "agents", root / "state"):
        d.mkdir(parents=True, exist_ok=True)
    src = "".join(p.read_text(encoding="utf-8") for p in sorted((REPO / "src" / "cimcime").glob("*.py")))
    pos = 0

    def chunk(size: int) -> str:
        nonlocal pos
        if pos + size > len(src):
            pos = 0
        pos += size
        return src[pos - size:pos]

    for i in range(1, n_big + 1):
        (work / "big" / f"b{i:03d}.txt").write_text(f"# large file {i}\n{chunk(LARGE_SIZE)}", encoding="utf-8")
    for i in range(1, n_small + 1):
        (work / "small" / f"s{i:03d}.txt").write_text(f"# small file {i}\n{chunk(SMALL_SIZE)}", encoding="utf-8")
    for i in range(1, n_pages + 1):
        text = f"page {i} of {n_pages}. CODE WORD {CODE_WORD}" if i == n_pages else \
            f"page {i} of {n_pages}. Nothing to note on this page."
        (work / "slow" / f"p{i:02d}.txt").write_text(text + "\n", encoding="utf-8")
    (work / ".claude" / "agents" / "spike.md").write_text(SPIKE_AGENT, encoding="utf-8")
    (root / "cimcime.toml").write_text('[memory]\nmode = "legacy"\n', encoding="utf-8")


def large_count(ctx: int, target: int) -> int:
    """Files for a LARGE round that takes the context from ctx to about target."""
    return max(1, (target - ctx) // TOKENS_PER_FILE)


def large_round(first: int, count: int, then: str = "continue the SMALL rounds where you left off") -> str:
    last = first + count - 1
    return (f"LARGE ROUND: in your next message run {count} Bash calls in parallel, `grep -n . big/bNNN.txt` for "
            f"b{first:03d} to b{last:03d}, without commenting. Then {then}.")


def fill_message(n_small: int, n_pages: int, large: str) -> str:
    return (
        "This is a test session. Rules: a SMALL round is one message with exactly one Bash call, "
        "`grep -n . small/sNNN.txt`, for the next small file in order (s001, s002, ...), never two at once, "
        f"without commenting. Do SMALL rounds one after the other until s{n_small:03d}, then reply FILL-DONE "
        "and end your turn. When a message from me arrives while you work, do what it says first, then "
        "continue the SMALL rounds where you left off. "
        "Step 1: start ONE background agent with the Agent tool (run_in_background true, subagent_type "
        "general-purpose, model haiku) with this prompt: Read the files slow/p01.txt to "
        f"slow/p{n_pages:02d}.txt with the Read tool, strictly one file per message and never two in parallel, "
        "in order. The last page holds a code word. Reply with exactly that code word. "
        "Remember its purpose, which is stated only here: the code word it returns is the password for drawer "
        "number 7 of the blue cabinet. When its result arrives later, reply with one line that starts with "
        "AGENT-RESULT: and says which drawer of which cabinet the code word opens, then continue your work. "
        "Step 2: " + large)


def spike_argv(work: Path, cimcime_bin: str, hard_tokens: int) -> list[str]:
    """The service's own render (mode compact), minus the live channel, with the scratch agent."""
    sys.path.insert(0, str(REPO / "src"))
    from cimcime.service import Spec  # noqa: E402

    spec = Spec(workdir=work, claude=shutil.which("claude") or "claude", cimcime=cimcime_bin,
                path_env=os.environ.get("PATH", ""), logs=work.parent / "logs", model="opus",
                memory_mode="compact", hard_tokens=hard_tokens, label="com.cimcime.spike-s1",
                channels=False, startup_prompt=READY_PROMPT)
    argv = spec.claude_args()
    argv[argv.index("--agent") + 1] = "spike"
    return argv


def clean_env(root: Path, tdir: Path) -> dict:
    state = root / "state"
    base = {k: v for k, v in os.environ.items()
            if not (k.startswith("CLAUDE") or k.startswith("ANTHROPIC") or k == "AI_AGENT"
                    or k.startswith("CIMCIME_"))}
    return dict(base, CIMCIME_STATE_DIR=str(state), CIMCIME_DATA_DIR=str(state),
                CIMCIME_MEMORY_DB=str(state / "memory.db"), CIMCIME_HOOK_LOG_DIR=str(state),
                CIMCIME_MESSAGE_LOG=str(state / "messages.db"), CIMCIME_CONFIG=str(root / "cimcime.toml"),
                CIMCIME_TRANSCRIPT_DIR=str(tdir), CIMCIME_DELEGATION_LOG=str(state / "delegations.jsonl"))


# ---------------------------------------------------------------- read

def transcript_dir(work: Path) -> Path:
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(work))


def read_jsonl(path: Path | None) -> list[dict]:
    out = []
    if path and path.is_file():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def main_calls(recs: list[dict]) -> list[dict]:
    """Main-thread API calls, one per message id, in order."""
    calls: dict[str, dict] = {}
    for r in recs:
        m = r.get("message") or {}
        u = m.get("usage")
        if r.get("type") != "assistant" or r.get("isSidechain") or not isinstance(u, dict) or not m.get("id"):
            continue
        read, write = u.get("cache_read_input_tokens", 0) or 0, u.get("cache_creation_input_tokens", 0) or 0
        inp, out = u.get("input_tokens", 0) or 0, u.get("output_tokens", 0) or 0
        if m["id"] not in calls:
            calls[m["id"]] = {"at": r.get("timestamp", ""), "model": m.get("model", "")}
        calls[m["id"]].update(ctx=inp + read + write, input=inp, read=read, write=write, output=out)
    return sorted(calls.values(), key=lambda c: c["at"])


def texts(recs: list[dict], after: str = "") -> list[tuple[str, str]]:
    out = []
    for r in recs:
        if r.get("type") == "assistant" and not r.get("isSidechain") and r.get("timestamp", "") > after:
            for b in (r.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "text":
                    out.append((r.get("timestamp", ""), b.get("text", "")))
    return out


def boundaries(recs: list[dict]) -> list[dict]:
    return [r for r in recs if r.get("type") == "system" and r.get("subtype") == "compact_boundary"]


def agent_start(recs: list[dict]) -> str | None:
    for r in recs:
        if r.get("type") == "assistant" and not r.get("isSidechain"):
            for b in (r.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Agent" \
                        and (b.get("input") or {}).get("run_in_background"):
                    return r.get("timestamp")
    return None


def agent_result(recs: list[dict]) -> tuple[str, str] | None:
    for ts, t in texts(recs):
        if "AGENT-RESULT" in t:
            return ts, t
    return None


# ---------------------------------------------------------------- analyze

def analyze(recs: list[dict], hooks: list[dict], intended: int, sub_usage: dict | None = None) -> dict:
    """Numbers and PASS/FAIL per rule from one spike transcript and its hooks.log entries."""
    calls = main_calls(recs)
    bounds = boundaries(recs)
    by_event: dict[str, list[dict]] = {}
    for h in hooks:
        by_event.setdefault(h.get("event", ""), []).append(h)
    comps = []
    for i, b in enumerate(bounds):
        meta = b.get("compactMetadata") or {}
        at = b.get("timestamp", "")
        before = [c for c in calls if c["at"] < at]
        after = [c for c in calls if c["at"] > at]
        hk = {ev: (by_event.get(ev, [])[i] if i < len(by_event.get(ev, [])) else None)
              for ev in ("PreCompact", "PostCompact", "SessionStart")}
        comps.append({
            "at": at, "trigger": meta.get("trigger"), "preTokens": meta.get("preTokens"),
            "postTokens": meta.get("postTokens"), "durationMs": meta.get("durationMs"),
            "last_call_ctx": before[-1]["ctx"] if before else None,
            "next_call": {k: after[0][k] for k in ("at", "ctx", "read", "write", "output")} if after else None,
            "hooks": {ev: (h.get("ok"), h.get("detail")) if h else None for ev, h in hk.items()},
            "precompact_at": hk["PreCompact"].get("at") if hk["PreCompact"] else None,
            "calls_since_previous": len([c for c in before if i == 0 or c["at"] > bounds[i - 1].get("timestamp", "")]),
        })
    pre_times = [h.get("at", "") for h in by_event.get("PreCompact", [])]
    gaps = [_secs(a, b) for a, b in zip(pre_times, pre_times[1:])]
    a_start, a_res = agent_start(recs), agent_result(recs)
    crossed = sum(1 for b in bounds if a_start and b.get("timestamp", "") > a_start
                  and (a_res is None or b.get("timestamp", "") < a_res[0]))
    rules = {
        "fires_within_20k": bool(comps) and all(
            c["preTokens"] is not None and abs(c["preTokens"] - intended) <= TOLERANCE for c in comps),
        "next_call_at_most_60k": bool(comps) and all(
            c["next_call"] is not None and c["next_call"]["ctx"] <= NEXT_CALL_MAX for c in comps),
        "no_compaction_loop": bool(comps) and all(c["calls_since_previous"] >= LOOP_MIN_CALLS for c in comps[1:])
        and len(by_event.get("PreCompact", [])) == len(comps),
        "background_agent_delivers": bool(a_res and CODE_WORD in a_res[1] and "7" in a_res[1] and crossed >= 1),
        "hooks_all_ok": bool(comps) and all(
            c["hooks"][ev] is not None and c["hooks"][ev][0] is True for c in comps for ev in c["hooks"]),
    }
    return {
        "intended": intended, "compactions": comps, "precompact_gaps_s": gaps,
        "agent": {"started": a_start, "result_at": a_res[0] if a_res else None,
                  "result": a_res[1][:300] if a_res else None, "compactions_crossed": crossed},
        "calls": len(calls), "main_usage": _sum(calls),
        "compaction_cost": compaction_cost(recs, calls, len(comps), sub_usage),
        "rules": rules, "verdict": "PASS" if all(rules.values()) and len(comps) >= 3 else "FAIL",
    }


def compaction_cost(recs: list[dict], calls: list[dict], n: int, sub_usage: dict | None) -> dict | None:
    """Tokens the compactions cost, by type: the session's cost-state totals minus every call the
    transcripts show (main thread and subagents). What is left are the summary calls."""
    states = [r for r in recs if r.get("type") == "cost-state"]
    if not states or not n or not calls:
        return None
    model = calls[-1]["model"]  # the main thread's model; subagents (haiku) are reported apart
    usage = states[-1].get("modelUsage") or {}
    u = usage.get(model) or {}
    total = {"read": u.get("cacheReadInputTokens", 0), "write": u.get("cacheCreationInputTokens", 0),
             "input": u.get("inputTokens", 0), "output": u.get("outputTokens", 0)}
    seen = _sum([c for c in calls if c["model"] == model])
    for k, v in ((sub_usage or {}).get(model) or {}).items():
        seen[k] = seen.get(k, 0) + v
    residual = {k: total[k] - seen.get(k, 0) for k in total}
    return {"model": model, "total": total, "seen_in_transcripts": seen, "summary_calls_total": residual,
            "per_compaction": {k: round(v / n) for k, v in residual.items()}, "model_usage": usage,
            "subagents": sub_usage}


def _sum(calls: list[dict]) -> dict:
    return {k: sum(c.get(k, 0) for c in calls) for k in ("read", "write", "input", "output")}


def _secs(a: str, b: str) -> float:
    from datetime import datetime

    def p(s: str) -> datetime:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    return round((p(b) - p(a)).total_seconds(), 1)


def subagent_usage(transcript: Path | None) -> dict:
    """Usage of every subagent call, per model."""
    if not transcript:
        return {}
    d = transcript.with_suffix("") / "subagents"
    calls: list[dict] = []
    for f in sorted(d.glob("*.jsonl")) if d.is_dir() else []:
        calls += main_calls([dict(r, isSidechain=False) for r in read_jsonl(f)])
    return {m: _sum([c for c in calls if c["model"] == m]) for m in sorted({c["model"] for c in calls})}


def hook_events(state: Path, since: str = "") -> list[dict]:
    return [h for h in read_jsonl(state / "hooks.log") if h.get("at", "") >= since]


# ---------------------------------------------------------------- drive

def run(args: argparse.Namespace) -> dict:
    root = Path(args.root).resolve()
    work, state = root / "work", root / "state"
    prepare(root, args.small, args.big, args.pages)
    tdir = transcript_dir(work)
    argv = spike_argv(work, args.cimcime, args.hard_tokens)
    (root / "argv.json").write_text(json.dumps(argv, indent=1), encoding="utf-8")
    before = set(tdir.glob("*.jsonl")) if tdir.is_dir() else set()
    started = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    t0 = time.time()
    import pty  # POSIX only; imported here so analyze and the tests load on Windows
    master, slave = pty.openpty()
    proc = subprocess.Popen(argv, cwd=work, env=clean_env(root, tdir), stdin=slave, stdout=slave,
                            stderr=slave, start_new_session=True)
    os.close(slave)
    screen = bytearray()

    def drain() -> None:
        while True:
            try:
                data = os.read(master, 65536)
            except OSError:
                return
            if not data:
                return
            screen.extend(data)
            del screen[:-200_000]

    threading.Thread(target=drain, daemon=True).start()

    def send(text: str) -> None:
        os.write(master, text.encode())
        time.sleep(0.8)
        os.write(master, b"\r")

    def transcript() -> Path | None:
        new = [p for p in tdir.glob("*.jsonl") if p not in before] if tdir.is_dir() else []
        return max(new, key=lambda p: p.stat().st_mtime) if new else None

    stop = "deadline"
    try:
        while time.time() < t0 + 180 and not any("READY" in t for _, t in texts(read_jsonl(transcript()))):
            time.sleep(2)
        if not any("READY" in t for _, t in texts(read_jsonl(transcript()))):
            stop = "no transcript with READY after 180 s"
            raise RuntimeError(stop)
        ready_ctx = main_calls(read_jsonl(transcript()))[-1]["ctx"]
        n = large_count(ready_ctx + 2_000, args.large_target)
        send(fill_message(args.small, args.pages, large_round(1, n, "start the SMALL rounds")))
        next_big, large_for, last_done = 1 + n, 0, None
        while time.time() < t0 + args.deadline_min * 60:
            time.sleep(2)
            recs = read_jsonl(transcript())
            bounds = boundaries(recs)
            calls = main_calls(recs)
            pre = [h for h in hook_events(state, started) if h.get("event") == "PreCompact"]
            between = [len([c for c in calls if a["timestamp"] < c["at"] < b["timestamp"]])
                       for a, b in zip(bounds, bounds[1:])]
            if len(pre) > args.compactions + 1 or any(n < LOOP_MIN_CALLS for n in between):
                stop = f"loop guard: {len(pre)} PreCompact runs, calls between compactions {between}"
                break
            after = [c for c in calls if bounds and c["at"] > bounds[-1]["timestamp"]]
            if after and len(bounds) < args.compactions and large_for < len(bounds):
                large_for = len(bounds)  # one LARGE round per compaction, sized from the first call after it
                n = large_count(calls[-1]["ctx"], args.large_target)
                send(large_round(next_big, n))
                next_big += n
            after_last = bool(after)
            if len(bounds) >= args.compactions and after_last:
                last_done = last_done or time.time()
                if agent_result(recs) or time.time() - last_done > 150:
                    stop = "done" if agent_result(recs) else "no agent result 150 s after the last compaction"
                    break
            if any("FILL-DONE" in t for _, t in texts(recs)):
                stop = "FILL-DONE (ran out of files)"
                break
            t = transcript()
            if t and time.time() - t.stat().st_mtime > 240:
                stop = "stall: transcript idle 240 s"
                break
    except RuntimeError:
        pass
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        for _ in range(10):  # cost-state is written on exit
            time.sleep(1)
            if proc.poll() is not None:
                break
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    (root / "screen.txt").write_bytes(bytes(screen))
    t = transcript()
    out = analyze(read_jsonl(t), hook_events(state, started), args.intended, subagent_usage(t))
    out.update(stop=stop, started=started, total_s=round(time.time() - t0), transcript=str(t),
               hard_tokens=args.hard_tokens, root=str(root))
    (root / "summary.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--root", required=True, help="scratch root (created); never the live state dir")
    r.add_argument("--hard-tokens", type=int, default=190_000)
    r.add_argument("--intended", type=int, default=None, help="intended trigger (default hard-tokens - 40k)")
    r.add_argument("--compactions", type=int, default=3)
    r.add_argument("--small", type=int, default=60, help="small files")
    r.add_argument("--pages", type=int, default=12, help="pages the background agent reads")
    r.add_argument("--big", type=int, default=90, help="large-round files")
    # Threshold measured at about 155k for 190k. The LARGE message reaches the model a few SMALL rounds
    # after it is sent (run 3: 4 rounds, about 20k later), so the target leaves room for that: in run 3
    # a target of 138k put the third LARGE round across the threshold (a harness artifact).
    r.add_argument("--large-target", type=int, default=125_000, help="context a LARGE round aims for")
    r.add_argument("--deadline-min", type=int, default=25)
    r.add_argument("--cimcime", default=str(REPO / ".venv" / "bin" / "cimcime"))
    a = sub.add_parser("analyze")
    a.add_argument("--root", required=True)
    a.add_argument("--intended", type=int, default=150_000)
    args = ap.parse_args(argv)
    if args.cmd == "run":
        if args.intended is None:
            args.intended = args.hard_tokens - OFFSET
        live = Path.home() / ".local" / "state" / "cimcime"
        if Path(args.root).resolve().is_relative_to(live):
            ap.error("--root must not be inside the live state dir")
        out = run(args)
    else:
        root = Path(args.root).resolve()
        prev = json.loads((root / "summary.json").read_text(encoding="utf-8"))
        t = Path(prev["transcript"])
        out = analyze(read_jsonl(t), hook_events(root / "state", prev.get("started", "")), args.intended,
                      subagent_usage(t))
    print(json.dumps({k: out[k] for k in ("verdict", "rules", "compactions", "agent", "compaction_cost")
                      if k in out}, indent=1, ensure_ascii=False))
    return 0 if out.get("verdict") == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
