"""`cimcime context-report` (memory plan section 10, phase 0): how big the channel session's context gets and why.

Reads the top-level Claude Code transcripts of `--agent cimcime` sessions (rotation.AGENT_MARKER) and prints
aggregates only; no transcript text leaves this module except the descriptions of background agents that
ended without a result and, with `--incidents`, message-log candidates for the owner to confirm.

Definitions (as in the plan's section 1 measurement)
- call: one distinct `message.id` among main-thread (not sidechain) assistant records; `<synthetic>` skipped.
- context: input + cache-read + cache-creation tokens of a call.
- compaction: a `compact_boundary` system record (pre/post tokens, duration, trigger).
- growth sources: characters that entered the context, by kind: `cimcime` CLI output, other Bash output,
  Agent tool results, other tool results, task notifications and channel events, Cimcime's own text.
- reset simulation ("any point"): context is reset to `reset_to` the first call it reaches `threshold`; the
  saving is the sum over calls of actual minus simulated context. A real drop (compaction) restarts it.
- background agent without a result: an `Agent` dispatch with no task notification for its tool-use id and no
  `<agent-message from=...>` hand-back from its agent id in the same transcript. Cause: the session is still
  live, a restart (the next cimcime session began within RESTART_GAP_MIN), or the session simply ended.
- reply latency: from a Telegram message's `ts` to the first `reply` tool call after it was delivered;
  "during compaction" are the messages whose `ts` falls inside a compaction (boundary time minus duration).
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cimcime.rotation import AGENT_MARKER

REPLY_TOOL = "mcp__plugin_telegram_telegram__reply"
RESTART_GAP_MIN = 15
LIVE_MIN = 30
THRESHOLDS = (250_000, 150_000, 120_000, 100_000, 80_000)
RESET_TO = 40_000  # compaction lands at 38-47k (plan section 1)
_CIMCIME_CMD = re.compile(r"(^|[\s;&|(])(cimcime|python3? -m cimcime\.cli)\s")
_TOOL_USE_ID = re.compile(r"<tool-use-id>(toolu_\w+)</tool-use-id>")
_AGENT_MSG = re.compile(r'<agent-message from=\\?"(\w+)')
_AGENT_ID = re.compile(r"agentId: (\w+)")
_CHANNEL = re.compile(r'<channel source="[^"]*telegram[^"]*"[^>]*message_id="(\d+)"[^>]*ts="([^"]+)"')
# Outbound rows say "already" constantly; from Cimcime only an admission is a candidate.
ADMISSION_PATTERNS = re.compile(
    r"\b(you'?re right|my mistake|i forgot|i should have)\b|\b(haklısın|haklisin|hatam|unuttum)\b", re.I)
INCIDENT_PATTERNS = re.compile(
    r"\b(already|we said|i told you|told you|don'?t ask|you'?re right|my mistake|i forgot|again\?)\b"
    r"|\b(zaten|demiştim|demistim|söyledim|soyledim|sorma|haklısın|haklisin|hatam|unuttun)\b",
    re.I,
)


def _dt(value: str | None) -> datetime | None:
    try:
        d = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


@dataclass
class Call:
    at: datetime
    ctx: int
    input: int
    cache_read: int
    cache_write: int
    output: int
    write_1h: int
    write_5m: int


@dataclass
class Compaction:
    at: datetime
    pre: int
    post: int
    duration_ms: int
    trigger: str

    @property
    def started(self) -> datetime:
        return self.at - timedelta(milliseconds=self.duration_ms)


@dataclass
class Dispatch:
    tool_id: str
    at: datetime
    description: str
    agent_id: str | None = None
    completed: bool = False
    background: bool = True  # `run_in_background: true`; translator calls and the like are not counted as lost


@dataclass
class ChannelMessage:
    message_id: str
    sent: datetime
    delivered: datetime
    replied: datetime | None = None


@dataclass
class Session:
    path: Path
    calls: list[Call] = field(default_factory=list)
    compactions: list[Compaction] = field(default_factory=list)
    dispatches: list[Dispatch] = field(default_factory=list)
    growth: Counter = field(default_factory=Counter)
    messages: list[ChannelMessage] = field(default_factory=list)
    first: datetime | None = None
    last: datetime | None = None


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_text(b.get("text") if isinstance(b, dict) and "text" in b else
                             b.get("content") if isinstance(b, dict) else b) for b in content)
    return ""


def scan_session(path: Path) -> Session:
    s = Session(path)
    calls: dict[str, Call] = {}
    tool_kind: dict[str, str] = {}
    seen_blocks: set = set()
    done_tools: set[str] = set()
    done_agents: set[str] = set()
    replies: list[datetime] = []
    with path.open("rb") as fh:
        for raw in fh:
            for m in _TOOL_USE_ID.finditer(raw.decode("utf-8", "ignore")) if b"<tool-use-id>" in raw else ():
                done_tools.add(m.group(1))
            if b"<agent-message from=" in raw:
                done_agents.update(_AGENT_MSG.findall(raw.decode("utf-8", "ignore")))
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get("isSidechain"):
                continue
            at = _dt(rec.get("timestamp"))
            kind = rec.get("type")
            if at and kind in ("assistant", "user", "system"):
                s.first = s.first or at
                s.last = at
            if kind == "system" and rec.get("subtype") == "compact_boundary" and at:
                meta = rec.get("compactMetadata") or {}
                s.compactions.append(Compaction(at, int(meta.get("preTokens") or 0), int(meta.get("postTokens") or 0),
                                                int(meta.get("durationMs") or 0), str(meta.get("trigger") or "")))
            elif kind == "assistant" and at:
                msg = rec.get("message") or {}
                if msg.get("model") == "<synthetic>":
                    continue
                u = msg.get("usage")
                if isinstance(u, dict) and msg.get("id"):
                    cc = u.get("cache_creation") or {}
                    c = Call(at, 0, int(u.get("input_tokens") or 0), int(u.get("cache_read_input_tokens") or 0),
                             int(u.get("cache_creation_input_tokens") or 0), int(u.get("output_tokens") or 0),
                             int(cc.get("ephemeral_1h_input_tokens") or 0), int(cc.get("ephemeral_5m_input_tokens") or 0))
                    c.ctx = c.input + c.cache_read + c.cache_write
                    if c.ctx:  # one response is several records: the first time, the last usage
                        if msg["id"] in calls:
                            c.at = calls[msg["id"]].at
                        calls[msg["id"]] = c
                for i, b in enumerate(msg.get("content") or []):
                    # the same response is written as several records that may repeat blocks: count each once
                    key = b.get("id") or (msg.get("id"), i, len(b.get("text") or "")) if isinstance(b, dict) else None
                    if not isinstance(b, dict) or key in seen_blocks:
                        continue
                    seen_blocks.add(key)
                    if b.get("type") == "text":
                        s.growth["own text"] += len(b.get("text") or "")
                    elif b.get("type") == "tool_use":
                        name, inp = b.get("name"), b.get("input") or {}
                        if name == "Agent":
                            tool_kind[b["id"]] = "Agent results"
                            s.dispatches.append(Dispatch(b["id"], at, str(inp.get("description") or "")[:120],
                                                         background=str(inp.get("run_in_background")).lower() == "true"))
                        elif name == "Bash":
                            cmd = str(inp.get("command") or "")
                            tool_kind[b["id"]] = "cimcime CLI" if _CIMCIME_CMD.search(" " + cmd) else "other Bash"
                        else:
                            tool_kind[b.get("id", "")] = "other tools"
                        if name == REPLY_TOOL:
                            replies.append(at)
            elif kind == "user" and at:
                content = (rec.get("message") or {}).get("content")
                if isinstance(content, str):
                    s.growth["notifications and channel events"] += len(content)
                    origin = rec.get("origin") or {}
                    m = _CHANNEL.search(content)
                    if m and (origin.get("kind") == "channel" or "<channel" in content[:20]):
                        sent = _dt(m.group(2)) or at
                        s.messages.append(ChannelMessage(m.group(1), sent, at))
                elif isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            body = _text(b.get("content"))
                            s.growth[tool_kind.get(b.get("tool_use_id"), "other tools")] += len(body)
                            for d in s.dispatches:
                                if d.tool_id == b.get("tool_use_id") and d.agent_id is None:
                                    m = _AGENT_ID.search(body)
                                    d.agent_id = m.group(1) if m else None
                        elif isinstance(b, dict) and b.get("type") == "text":
                            s.growth["notifications and channel events"] += len(b.get("text") or "")
    s.calls = sorted(calls.values(), key=lambda c: c.at)
    for d in s.dispatches:
        d.completed = d.tool_id in done_tools or (d.agent_id is not None and d.agent_id in done_agents)
    replies.sort()
    for msg in s.messages:
        msg.replied = next((r for r in replies if r >= msg.delivered), None)
    return s


def simulate(ctxs: list[int], threshold: int, reset_to: int = RESET_TO) -> tuple[int, int]:
    """(tokens saved, resets) if context were reset to `reset_to` whenever it reached `threshold`."""
    offset = saved = resets = 0
    prev = None
    for c in ctxs:
        if prev is not None and c < prev * 0.5:  # a real compaction already reset it
            offset = 0
        prev = c
        eff = c - offset
        if eff >= threshold:
            offset = c - reset_to
            eff = reset_to
            resets += 1
        saved += c - eff
    return saved, resets


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def session_files(root: Path, now: datetime | None = None, days: float = 7) -> list[Path]:
    """Top-level transcripts of cimcime sessions written in the last `days`, oldest first."""
    now = now or datetime.now(timezone.utc)
    cutoff = now.timestamp() - days * 86400
    out = []
    for f in sorted(root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime):
        try:
            if f.stat().st_mtime < cutoff:
                continue
            with f.open("rb") as fh:
                head = fh.read(4 * 1024 * 1024)
            if AGENT_MARKER.search(head) or AGENT_MARKER.search(f.read_bytes()):
                out.append(f)
        except OSError:
            continue
    return out


def _latency(msgs: list[ChannelMessage]) -> dict:
    secs = [(m.replied - m.sent).total_seconds() for m in msgs if m.replied]
    return {"n": len(msgs), "answered": len(secs), "p50_s": _pct(secs, 50), "p90_s": _pct(secs, 90),
            "max_s": max(secs, default=0)}


def build_report(files: list[Path], now: datetime | None = None, days: float = 7) -> dict:
    now = now or datetime.now(timezone.utc)
    sessions = sorted((scan_session(f) for f in files), key=lambda s: s.first or now)
    calls = [c for s in sessions for c in s.calls]
    ctx = [c.ctx for c in calls]
    span_days = max(days if days < 3650 else 1, 1e-9)
    if calls and days >= 3650:
        span_days = max((calls[-1].at - calls[0].at).total_seconds() / 86400, 1 / 24)
    total = sum(ctx)
    comps = [c for s in sessions for c in s.compactions]
    sim = []
    for t in THRESHOLDS:
        saved = resets = 0
        for s in sessions:
            a, b = simulate([c.ctx for c in s.calls], t)
            saved, resets = saved + a, resets + b
        sim.append({"threshold": t, "saved_per_day": saved / span_days, "resets_per_day": resets / span_days})
    lost = []
    for i, s in enumerate(sessions):
        nxt = sessions[i + 1] if i + 1 < len(sessions) else None
        for d in s.dispatches:
            if d.completed or not d.background:
                continue
            if nxt is None and s.last and (now - s.last).total_seconds() < LIVE_MIN * 60:
                cause = "session still live"
            elif nxt and s.last and nxt.first and (nxt.first - s.last).total_seconds() <= RESTART_GAP_MIN * 60:
                cause = f"restart: next session started {(nxt.first - s.last).total_seconds() / 60:.0f} min later"
            else:
                cause = "session ended"
            lost.append({"session": s.path.stem[:8], "at": d.at.isoformat(), "description": d.description,
                         "minutes_before_end": round(((s.last or d.at) - d.at).total_seconds() / 60, 1), "cause": cause})
    growth = Counter()
    for s in sessions:
        growth.update(s.growth)
    msgs = [m for s in sessions for m in s.messages]
    during = [m for m in msgs if any(c.started <= m.sent <= c.at for c in comps)]
    starts = [s.calls[0].ctx for s in sessions if s.calls]
    return {
        "window_days": round(span_days, 2),
        "sessions": len(sessions),
        "calls": len(calls),
        "calls_per_day": len(calls) / span_days,
        "input_tokens": total,
        "input_per_day": total / span_days,
        "context": {"mean": total / len(ctx) if ctx else 0, "p50": _pct(ctx, 50), "p90": _pct(ctx, 90),
                    "p99": _pct(ctx, 99), "max": max(ctx, default=0),
                    # the part of each call's context above the line, as in plan section 1 (56% / 42%)
                    "share_over_100k": sum(c - 100_000 for c in ctx if c > 100_000) / total if total else 0,
                    "share_over_150k": sum(c - 150_000 for c in ctx if c > 150_000) / total if total else 0},
        "session_start": {"first_call_mean": sum(starts) / len(starts) if starts else 0},
        "cache": {"read": sum(c.cache_read for c in calls), "write": sum(c.cache_write for c in calls),
                  "write_1h": sum(c.write_1h for c in calls), "write_5m": sum(c.write_5m for c in calls),
                  "input": sum(c.input for c in calls), "output": sum(c.output for c in calls)},
        "compactions": {"count": len(comps), "per_day": len(comps) / span_days,
                        "items": [{"at": c.at.isoformat(), "trigger": c.trigger, "pre": c.pre, "post": c.post,
                                   "next_call_ctx": next((x.ctx for x in calls if x.at > c.at), None),
                                   "duration_s": c.duration_ms / 1000} for c in comps]},
        "growth_chars": dict(growth.most_common()),
        "simulation": sim,
        "agents": {"dispatched": sum(len(s.dispatches) for s in sessions),
                   "background": sum(d.background for s in sessions for d in s.dispatches), "without_result": lost},
        "reply_latency": {"all": _latency(msgs), "during_compaction": {**_latency(during), "messages": [
            {"message_id": m.message_id, "sent": m.sent.isoformat(),
             "reply_s": (m.replied - m.sent).total_seconds() if m.replied else None} for m in during]}},
    }


LOOP_RUN = 4  # compactions in a row of one session; fewer than this is never judged a loop


def health(root: Path, now: datetime | None = None, hours: float = 24) -> dict:
    """The live numbers `doctor` and the driver judge (gate a): compactions, p90 and mean context of the
    main-session calls in the last `hours`, and `tightest_run`: the fewest calls from the first to the last of
    LOOP_RUN consecutive compactions of one session (None when no session has that many)."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    calls, comps, runs = [], [], []
    for f in session_files(root, now, hours / 24):
        s = scan_session(f)
        calls += [c.ctx for c in s.calls if c.at >= since]
        own = sorted(c.at for c in s.compactions if c.at >= since)
        comps += own
        # per session: another session's calls or compactions say nothing about this one looping
        runs += [sum(first < c.at <= last for c in s.calls) for first, last in zip(own, own[LOOP_RUN - 1:])]
    return {"compactions": len(comps), "p90": _pct(calls, 90), "mean": sum(calls) / len(calls) if calls else 0,
            "calls": len(calls), "compaction_times": [t.isoformat() for t in sorted(comps)],
            "tightest_run": min(runs, default=None)}


def incidents(db: Path, now: datetime | None = None, days: float = 7) -> list[dict]:
    """Owner-repeat candidates (plan section 1.3): message-log rows of the last `days` that match a complaint
    or back-reference pattern, both directions. Candidates only: the owner confirms or strikes each."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT id, direction, message_id, sent_at, text FROM messages ORDER BY id").fetchall()
    finally:
        con.close()
    out = []
    for rid, direction, mid, sent_at, text in rows:
        at = _dt(sent_at)
        pattern = INCIDENT_PATTERNS if direction == "inbound" else ADMISSION_PATTERNS
        if at is None or at.isoformat() < since or not pattern.search(text or ""):
            continue
        out.append({"id": rid, "message_id": mid, "direction": direction, "sent_at": sent_at,
                    "text": " ".join((text or "").split())[:200]})
    return out


def _m(n: float) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k"


def render(r: dict) -> str:
    c = r["context"]
    lines = [
        f"context report: {r['sessions']} cimcime sessions, {r['calls']} calls over {r['window_days']} days",
        f"input: {_m(r['input_tokens'])} total, {_m(r['input_per_day'])}/day, {r['calls_per_day']:.0f} calls/day",
        f"context per call: mean {_m(c['mean'])}, p50 {_m(c['p50'])}, p90 {_m(c['p90'])}, p99 {_m(c['p99'])}, "
        f"max {_m(c['max'])}; share of input above 100k {c['share_over_100k']:.0%}, above 150k {c['share_over_150k']:.0%}",
        f"session start: first call {_m(r['session_start']['first_call_mean'])} on average",
        "cache: read {read}, write {write} (1h {w1}, 5m {w5}), uncached input {inp}, output {out}".format(
            read=_m(r["cache"]["read"]), write=_m(r["cache"]["write"]), w1=_m(r["cache"]["write_1h"]),
            w5=_m(r["cache"]["write_5m"]), inp=_m(r["cache"]["input"]), out=_m(r["cache"]["output"])),
        f"compactions: {r['compactions']['count']} ({r['compactions']['per_day']:.1f}/day)",
    ]
    lines += [f"  {i['at'][:16]} {i['trigger']} {_m(i['pre'])} -> {_m(i['post'])} summary, next call {_m(i['next_call_ctx'] or 0)}, in {i['duration_s']:.0f}s"
              for i in r["compactions"]["items"]]
    lines.append("growth sources (chars that entered the context):")
    lines += [f"  {k}: {_m(v)}" for k, v in r["growth_chars"].items()]
    lines.append(f"reset simulation (any point, reset to {_m(RESET_TO)}):")
    lines += [f"  {_m(s['threshold'])}: saves {_m(s['saved_per_day'])}/day with {s['resets_per_day']:.1f} resets/day"
              for s in r["simulation"]]
    a = r["agents"]
    lines.append(f"agents: {a['dispatched']} dispatched, {a['background']} in the background, "
                 f"{len(a['without_result'])} of those without a result")
    causes = Counter(x["cause"].split(":")[0] for x in a["without_result"])
    lines += [f"  {k}: {v}" for k, v in causes.most_common()]
    lat = r["reply_latency"]
    lines.append("owner message to reply: all p50 {a:.0f}s p90 {b:.0f}s (n={n}); during compaction p50 {c:.0f}s "
                 "p90 {d:.0f}s max {e:.0f}s (n={m})".format(
                     a=lat["all"]["p50_s"], b=lat["all"]["p90_s"], n=lat["all"]["n"],
                     c=lat["during_compaction"]["p50_s"], d=lat["during_compaction"]["p90_s"],
                     e=lat["during_compaction"]["max_s"], m=lat["during_compaction"]["n"]))
    return "\n".join(lines)


def run(argv: list[str]) -> int:
    from cimcime.message_log import default_path
    from cimcime.rotation import transcript_root

    p = argparse.ArgumentParser(prog="cimcime context-report")
    p.add_argument("--days", type=float, default=7)
    p.add_argument("--json", action="store_true", dest="as_json")
    p.add_argument("--incidents", action="store_true", help="owner-repeat candidates from the message log")
    p.add_argument("--agents", action="store_true", help="list each background agent that ended without a result")
    p.add_argument("--root", default=None, help="transcript directory (default: this project's, as rotation finds it)")
    args = p.parse_args(argv)
    now = datetime.now(timezone.utc)
    if args.incidents:
        found = incidents(default_path(), now, args.days)
        if args.as_json:
            print(json.dumps(found, ensure_ascii=False))
        else:
            print(f"{len(found)} candidate(s) in {args.days:g} days; confirm or strike each:")
            for i in found:
                print(f"  m{i['message_id']} {i['sent_at'][:16]} {i['direction']}: {i['text']}")
        return 0
    t0 = time.monotonic()
    root = Path(args.root) if args.root else transcript_root()
    report = build_report(session_files(root, now, args.days), now, args.days)
    report["scan_seconds"] = round(time.monotonic() - t0, 1)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False))
        return 0
    print(render(report))
    if args.agents:
        for a in report["agents"]["without_result"]:
            print(f"  {a['at'][:16]} {a['session']} {a['description']!r}: {a['cause']}")
    return 0
