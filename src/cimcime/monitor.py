"""`cimcime status`: a read-only snapshot of what the session is doing right now.

Built only from local files (no GitHub, no model call), so it answers even when the session is
wedged: the newest session transcript (current/last tool calls, tools still running, subagent
activity), the service state, the watchdog health log, and the Telegram message log.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from cimcime import service, watchdog
from cimcime.config import data_dir
from cimcime.message_log import default_path

TAIL_LINES = 400  # transcript lines inspected; enough for the recent tool trail


def _short(s: str, n: int = 110) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def describe_tool(name: str, inp: dict) -> str:
    detail = inp.get("command") or inp.get("description") or inp.get("file_path") or inp.get("prompt") or inp.get("url") or ""
    if name == "Agent":
        detail = f"{inp.get('subagent_type', '')}: {inp.get('description', '')}"
    return f"{name} {_short(detail)}".strip()


def newest_transcript(workdir: Path | None = None) -> Path | None:
    files = [f for f in watchdog.activity_files([], workdir) if f.suffix == ".jsonl"]
    return files[0] if files else None


def parse_transcript(path: Path) -> dict:
    """Return recent tool trail, tools still awaiting a result, and last-event time."""
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()[-TAIL_LINES:]
    except OSError:
        return {"trail": [], "running": [], "last_event": None}
    trail: list[tuple[str, str]] = []
    pending: dict[str, tuple[str, str]] = {}
    last = None
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") not in ("assistant", "user"):
            continue  # skips api-request-blob copies that re-list finished tool calls
        ts = d.get("timestamp")
        if ts:
            last = ts
        content = (d.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                item = (ts or "", describe_tool(block.get("name", "?"), block.get("input") or {}))
                trail.append(item)
                pending[block.get("id", "")] = item
            elif block.get("type") == "tool_result":
                pending.pop(block.get("tool_use_id", ""), None)
    return {"trail": trail[-8:], "running": list(pending.values()), "last_event": last}


_NOTIFICATION_RE = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
_TASK_ID_RE = re.compile(r"<task-id>\s*([^<\s]+)\s*</task-id>")
_TOOL_USE_ID_RE = re.compile(r"<tool-use-id>\s*([^<\s]+)\s*</tool-use-id>")
_STATUS_RE = re.compile(r"<status>\s*([^<\s]+)\s*</status>")
# A notification with one of these statuses (or none we recognise as live) ends a background task.
# Unknown statuses count as still running: the safe side for anything that restarts the session.
_LIVE_STATUSES = {"running", "pending", "started", "in_progress"}


def session_work(path: Path) -> dict:
    """What the session has started and not finished, read from the WHOLE transcript (not the tail):

    - ``in_flight``: tool calls with no tool_result yet (as `parse_transcript` finds them);
    - ``background``: Agent runs and Bash commands launched in the background (their tool_result
      carries ``toolUseResult.isAsync``/``agentId`` or ``backgroundTaskId``) for which no
      ``<task-notification>`` with a final status has arrived. A restart kills all of these.

    Each entry is ``(timestamp, description)``; background entries also carry the task id. Shapes
    verified against Claude Code transcripts of 2026-12 (field names only); unknown shapes are ignored.
    """
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return {"in_flight": [], "background": []}
    pending: dict[str, tuple[str, str]] = {}
    launched: dict[str, tuple[str, str, str]] = {}  # task id -> (ts, desc, tool_use_id)
    finished: set[str] = set()
    last: dict | None = None  # newest main-thread user/assistant record
    for line in lines:
        if "<task-notification>" in line:
            for block in _NOTIFICATION_RE.findall(line):
                status = _STATUS_RE.search(block)
                if status and status.group(1).lower() not in _LIVE_STATUSES:
                    finished.update(_TASK_ID_RE.findall(block))
                    finished.update(_TOOL_USE_ID_RE.findall(block))
        if '"assistant"' not in line and '"user"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("type") not in ("assistant", "user") or d.get("isSidechain"):
            continue
        last = d
        ts = d.get("timestamp") or ""
        content = (d.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                pending[block.get("id", "")] = (ts, describe_tool(block.get("name", "?"), block.get("input") or {}))
            elif block.get("type") == "tool_result":
                use_id = block.get("tool_use_id", "")
                started = pending.pop(use_id, (ts, "unknown tool"))
                result = d.get("toolUseResult")
                if isinstance(result, dict):
                    task = (result.get("agentId") if result.get("isAsync") else None) or result.get("backgroundTaskId")
                    if task:
                        launched[str(task)] = (started[0], started[1], use_id)
    background = [(ts, desc, task) for task, (ts, desc, use_id) in launched.items()
                  if task not in finished and use_id not in finished]
    return {"in_flight": list(pending.values()), "background": background,
            "turn_open": last is not None and not turn_ended(last)}


# Stop reasons after which the model is not going to continue on its own. Unknown or missing values are
# judged by the content (a tool_use block means the turn goes on).
_TURN_END_STOPS = {"end_turn", "stop_sequence"}


def turn_ended(record: dict) -> bool:
    """Did this main-thread record end the model's turn? Only an assistant record with no tool_use block
    and a stop_reason that is end_turn, stop_sequence or absent does. A user record (a tool result, an
    owner message) means the model is about to answer. Shape inferred from Claude Code transcripts
    (message.stop_reason, content blocks); anything else counts as an open turn, the safe side."""
    if record.get("type") != "assistant":
        return False
    msg = record.get("message")
    if not isinstance(msg, dict):
        return False
    stop = msg.get("stop_reason")
    if stop is not None and stop not in _TURN_END_STOPS:
        return False
    content = msg.get("content")
    return not (isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content))


def _age(ts: str | None, now: datetime) -> str:
    if not ts:
        return "unknown"
    secs = int((now - watchdog._parse(ts)).total_seconds())
    return f"{secs}s ago" if secs < 120 else f"{secs // 60}m ago"


def _tail(path: Path, n: int) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").splitlines()[-n:]
    except OSError:
        return []


DISPATCH_TOOLS = ("Agent", "Task")
UNSET_MODEL = "unset"


def dispatch_counts(root: Path, now: datetime, hours: int = 24) -> dict[str, int]:
    """Agent dispatches per requested model in the last `hours`, across every transcript under `root`
    (top-level sessions and their subagents/ directories, so a category-agent's topic dispatches count
    too). Each tool_use id counts once even when a record is copied into several files. A dispatch
    without a `model` input is counted as "unset": it ran on the agent's frontmatter model or the
    session default, i.e. it bypassed `model-select` (owner m2332). Files not written in the window
    are skipped without reading them."""
    cutoff = now.timestamp() - hours * 3600
    seen: set[str] = set()
    counts: dict[str, int] = {}
    try:
        files = [f for f in root.rglob("*.jsonl") if f.stat().st_mtime >= cutoff]
    except OSError:
        return counts
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            if '"tool_use"' not in line or not any(f'"name":"{t}"' in line.replace(" ", "") for t in DISPATCH_TOOLS):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict) or d.get("type") != "assistant":
                continue
            ts = d.get("timestamp")
            try:
                if not ts or watchdog._parse(ts).timestamp() < cutoff:
                    continue
            except ValueError:
                continue
            content = (d.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") not in DISPATCH_TOOLS:
                    continue
                use_id = block.get("id") or f"{f}:{ts}"
                if use_id in seen:
                    continue
                seen.add(use_id)
                model = (block.get("input") or {}).get("model") or UNSET_MODEL
                counts[model] = counts.get(model, 0) + 1
    return counts


def dispatch_line(counts: dict[str, int], hours: int = 24) -> str:
    if not counts:
        return f"agent dispatches ({hours}h): none"
    parts = ", ".join(f"{m} {n}" for m, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    line = f"agent dispatches ({hours}h): {parts}"
    if counts.get(UNSET_MODEL):
        line += f" [{counts[UNSET_MODEL]} without model-select]"
    return line


def awaiting_lines(now: datetime) -> list[str]:
    """Queue items blocked on the owner (ADR-0023), oldest first. Never raises."""
    try:
        from cimcime.workqueue import WorkQueue, awaiting_age

        items = sorted(WorkQueue().awaiting(), key=lambda i: i.get("awaiting_since") or 0)
    except Exception as exc:  # status must never crash
        return [f"awaiting owner: unknown ({type(exc).__name__})"]
    if not items:
        return ["awaiting owner: none"]
    out = [f"awaiting owner: {len(items)}"]
    for i in items:
        age = awaiting_age(i, now.timestamp()) or "awaiting ?"
        note = f" | {_short(i['note'], 80)}" if i.get("note") else ""
        out.append(f"  - #{i['id']} ({age}): {_short(i['task'], 80)}{note}")
    return out


def snapshot(now: datetime | None = None, workdir: Path | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    out = [f"Cimcime status @ {now:%Y-%m-%d %H:%M:%SZ}"]
    try:
        out.append(f"service: {'running' if service.is_running() else 'NOT running'}")
    except Exception as exc:  # status must never crash
        out.append(f"service: unknown ({exc})")

    tr = newest_transcript(workdir)
    if tr:
        info = parse_transcript(tr)
        out.append(f"last session activity: {_age(info['last_event'], now)} ({tr.name})")
        if info["running"]:
            out.append("running now (no result yet):")
            out += [f"  - {_age(ts, now)}: {desc}" for ts, desc in info["running"]]
        else:
            out.append("running now: nothing (idle or between steps)")
        out.append("recent tool trail:")
        out += [f"  - {_age(ts, now)}: {desc}" for ts, desc in info["trail"]] or ["  (none)"]
    else:
        out.append("session transcript: none found")
    try:
        from cimcime import rotation
        from cimcime.workqueue import state_dir

        out += rotation.status_lines(state_dir(), now.timestamp(),
                                     transcript=rotation.main_transcript(rotation.transcript_root(workdir)))
    except Exception as exc:  # status must never crash
        out.append(f"context: unknown ({type(exc).__name__})")

    try:
        from cimcime import rotation

        out.append(dispatch_line(dispatch_counts(rotation.transcript_root(workdir), now)))
    except Exception as exc:  # status must never crash
        out.append(f"agent dispatches: unknown ({type(exc).__name__})")

    try:
        from cimcime import memory

        out.append(memory.status_line(memory.index_lag(memory.default_path(), default_path(), now), now))
    except Exception as exc:  # status must never crash
        out.append(f"memory index: unknown ({type(exc).__name__})")

    un = watchdog.oldest_unanswered(default_path(), now)
    out.append(f"oldest unanswered Telegram message: {f'{un.age_min} min' if un else 'none'}"
               + (" (possible unseen message: id gap, run `cimcime unanswered-messages <chat>`)"
                  if un and un.key.startswith("gap:") else ""))
    try:
        from cimcime.workqueue import ledger_summary

        out.append(ledger_summary())
    except Exception as exc:  # status must never crash
        out.append(f"queue wait: unknown ({exc})")
    out += awaiting_lines(now)
    try:
        from cimcime.config import active_profile

        name, source, warning = active_profile()
        out.append(f"profile: {name} ({source})" + (f"; warning: {warning}" if warning else ""))
    except Exception as exc:  # noqa: BLE001 - status must never crash
        out.append(f"profile: unknown ({type(exc).__name__})")
    try:
        from cimcime import worker_meter

        out.append(worker_meter.cap_line(worker_meter.cap_status(now.timestamp())))
    except Exception as exc:  # status must never crash
        out.append(f"worker daily cap: unknown ({type(exc).__name__})")
    try:
        from cimcime import worker_meter

        out.append(worker_meter.pick_line(worker_meter.pick_summary(7, now.timestamp())))
    except Exception as exc:  # status must never crash
        out.append(f"model picks: unknown ({type(exc).__name__})")
    try:
        from cimcime import job_log

        out += job_log.status_lines(now.timestamp())
    except Exception as exc:  # status must never crash
        out.append(f"jobs: unknown ({type(exc).__name__})")
    health = _tail(data_dir() / "logs" / "health.log", 3)
    out.append("watchdog health (last 3):")
    out += [f"  {h}" for h in health] or ["  (no health.log yet)"]
    return "\n".join(out)
