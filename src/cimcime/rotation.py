"""Session rotation (plan WP2, fix A; ADR-0022).

The main session re-reads its whole context on every model call (measured 2026-11-07..12-03: mean
about 175k tokens per call, p90 463k, max 951k, one compaction in 27 days). Rotation ends a session
at about 150k context, at a safe point, after writing a handoff brief (`cimcime.handoff`) that the
next session reads first.

`decide()` is pure. `tick()` gathers its inputs and is called by every continuity driver pass; with
rotation off (the default) it only reports what it would do, and the driver logs that in its
predicate line (`rotation=would-rotate reason=...`). With it on, a rotation writes the brief, verifies
it, appends to `rotation.log` and only then restarts the session through `service.restart`, the path
the watchdog and the driver already use.

Settings: defaults below, overridden by a `[rotation]` table in cimcime.toml, overridden by env vars
(`CIMCIME_ROTATION=1` turns it on; `CIMCIME_ROTATION_<FIELD>` for the numbers, e.g.
`CIMCIME_ROTATION_THRESHOLD_TOKENS`).
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import time
from dataclasses import dataclass, fields, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from cimcime.config import channel_log_dir, data_dir

ENABLE_ENV = "CIMCIME_ROTATION"
TRANSCRIPT_DIR_ENV = "CIMCIME_TRANSCRIPT_DIR"  # override of ~/.claude/projects/<slug of cwd>
LOG_FILE = "rotation.log"
AGENT_MARKER = re.compile(rb'"agentSetting"\s*:\s*"cimcime"')
_CHUNK_BYTES = 1024 * 1024
_MARKER_OVERLAP = 256  # longer than any spacing of the marker, so a marker split across chunks is found


@dataclass(frozen=True)
class Settings:
    enabled: bool = False  # CIMCIME_ROTATION=1; off = dry run, log only
    threshold_tokens: int = 150_000  # rotate at or above this context size ...
    idle_min: float = 10  # ... once the session has been idle this long (continuity.IDLE_MIN, the driver's own)
    owner_quiet_min: float = 10  # never within this long of the owner's last message
    ceiling_tokens: int = 400_000  # above this, `status` warns; still no rotation through running work
    cooldown_min: float = 30  # at most one rotation per this many minutes
    brief_max_tokens: int = 3_000  # hard cap of the handoff brief
    outbound_count: int = 5  # last outbound messages quoted in the brief (promise places)
    promise_window_h: float = 24  # queue items created this recently are listed (promise places)
    stale_brief_h: float = 6  # `handoff --latest` flags an older brief as stale
    blocking_verdicts: tuple = ("defer", "stop_dev")  # usage verdicts that forbid a rotation

    @classmethod
    def load(cls, env: dict | None = None, toml: dict | None = None) -> "Settings":
        env = os.environ if env is None else env
        if toml is None:
            try:
                from cimcime.config import load_config

                toml = load_config().get("rotation") or {}
            except Exception:  # noqa: BLE001 - a broken config file must not stop the driver
                toml = {}
        s = cls()
        values: dict = {}
        for f in fields(cls):
            raw = toml.get(f.name)
            key = ENABLE_ENV if f.name == "enabled" else f"{ENABLE_ENV}_{f.name.upper()}"
            if env.get(key) not in (None, ""):
                raw = env[key]
            if raw is None:
                continue
            default = getattr(s, f.name)
            try:
                if isinstance(default, bool):
                    values[f.name] = raw if isinstance(raw, bool) else str(raw).strip().lower() in ("1", "true", "yes", "on")
                elif isinstance(default, tuple):
                    values[f.name] = tuple(raw) if isinstance(raw, (list, tuple)) else tuple(x.strip() for x in str(raw).split(",") if x.strip())
                else:
                    values[f.name] = type(default)(raw)
            except (TypeError, ValueError):
                continue  # a bad value keeps the default
        return replace(s, **values)


@dataclass(frozen=True)
class Inputs:
    context_tokens: int | None
    idle_min: float | None = None  # minutes since the newest terminal/transcript write
    message_log_readable: bool = True  # False: unanswered/recent owner messages cannot be ruled out
    tool_in_flight: int = 0
    turn_open: bool = False  # last main-thread record is not an assistant message that ended its turn
    activity_resolved: bool = True  # False: the terminal log could not be found, idleness is unknowable
    background_running: int = 0
    owner_unanswered: bool = False
    owner_msg_age_min: float | None = None  # minutes since the owner's last inbound message
    usage_verdict: str | None = None
    service_running: bool = True
    queue_paused: bool = False
    rotated_this_session: bool = False
    last_rotation_age_min: float | None = None


@dataclass(frozen=True)
class Verdict:
    action: str  # rotate | wait | never
    reason: str  # one token, no spaces (it goes into the driver's log line)
    warning: str | None = None  # owner-visible: context above the hard ceiling


def decide(i: Inputs, s: Settings) -> Verdict:
    """rotate: all rules hold. never: a safety rule forbids a rotation now (running work, the owner,
    usage, the owner's pause switch). wait: safe, but not due (context below threshold, not idle long
    enough, cooldown). Above the ceiling the verdict carries a warning; it never forces a rotation."""
    ctx = i.context_tokens
    warning = None
    if ctx is not None and ctx >= s.ceiling_tokens:
        warning = f"context {ctx:,} tokens is at or above the {s.ceiling_tokens:,} ceiling"
    if ctx is None:
        return Verdict("wait", "no-context-data")
    if ctx < s.threshold_tokens:
        return Verdict("wait", f"below-threshold:{ctx}<{s.threshold_tokens}", warning)
    never = None
    if i.queue_paused:
        never = "queue-paused"
    elif not i.message_log_readable:
        never = "message-log-unreadable"
    elif i.background_running:
        never = f"background-work-running:{i.background_running}"
    elif i.tool_in_flight:
        never = f"tool-call-in-flight:{i.tool_in_flight}"
    elif i.turn_open:
        never = "turn-in-progress"
    elif not i.activity_resolved:
        never = "activity-files-unresolved"
    elif i.owner_unanswered:
        never = "owner-message-unanswered"
    elif i.owner_msg_age_min is not None and i.owner_msg_age_min < s.owner_quiet_min:
        never = f"owner-message-recent:{i.owner_msg_age_min:.0f}m<{s.owner_quiet_min:g}m"
    elif not i.service_running:
        never = "service-not-running"
    elif i.usage_verdict in s.blocking_verdicts:
        never = f"usage-{i.usage_verdict}"
    elif i.rotated_this_session:
        never = "already-rotated-this-session"
    if never:
        return Verdict("never", never, warning)
    if i.idle_min is None:
        return Verdict("wait", "no-activity-data", warning)
    if i.idle_min < s.idle_min:
        return Verdict("wait", f"not-idle:{i.idle_min:.0f}m<{s.idle_min:g}m", warning)
    if i.last_rotation_age_min is not None and i.last_rotation_age_min < s.cooldown_min:
        return Verdict("wait", f"cooldown:{i.last_rotation_age_min:.0f}m<{s.cooldown_min:g}m", warning)
    return Verdict("rotate", f"context:{ctx}>={s.threshold_tokens},idle:{i.idle_min:.0f}m", warning)


# --- transcript --------------------------------------------------------------------------------

def session_plist() -> Path:
    from cimcime import service

    return Path.home() / "Library" / "LaunchAgents" / f"{service.CHANNEL_LABEL}.plist"


def session_workdir() -> Path:
    """The directory the channel session runs in, which names its transcript folder. Read from the installed
    session unit, so a job started elsewhere (launchd starts one without WorkingDirectory in /) still finds
    the session. Without a readable unit (not installed, not macOS): the current directory."""
    try:
        # The template's comments contain "--", which plutil accepts and plistlib (expat) rejects.
        unit = plistlib.loads(re.sub(rb"<!--.*?-->", b"", session_plist().read_bytes(), flags=re.DOTALL))
        workdir = Path(unit["WorkingDirectory"])
    except Exception:  # noqa: BLE001 - missing or malformed unit: fall back
        return Path.cwd()
    return workdir if workdir.is_absolute() else Path.cwd()


def transcript_root(workdir: Path | None = None) -> Path:
    if os.environ.get(TRANSCRIPT_DIR_ENV):
        return Path(os.environ[TRANSCRIPT_DIR_ENV])
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(workdir or session_workdir()))
    return Path.home() / ".claude" / "projects" / slug


TERMINAL_LOGS = ("launchd-telegram-channel.out", "channel.out")


def terminal_logs(workdir: Path | None = None) -> list[Path]:
    """The channel session's terminal output files that exist, the one written last at the end (the watchdog
    reads the screen text from the last one).

    install_telegram_launchd.sh writes to channel_log_dir(); `cimcime service install` to data_dir()/logs.
    A unit installed before 2026-12-22 still writes to <repo>/logs, which the watchdog has as its data dir
    (scripts/watchdog.sh) and the continuity job as its working directory."""
    dirs = [channel_log_dir(), data_dir() / "logs"]
    if not os.environ.get("CIMCIME_DATA_DIR"):
        dirs.append((workdir or session_workdir()) / "logs")
    found = []
    for p in (d / n for d in dict.fromkeys(dirs) for n in TERMINAL_LOGS):
        try:
            if p.is_file():
                found.append((p.stat().st_mtime, p))
        except OSError:  # the installer moved it away in between
            continue
    return [p for _, p in sorted(found, key=lambda x: x[0])]


def session_activity_files(transcript: Path | None) -> list[Path] | None:
    """watchdog.activity_files over the resolved terminal logs, plus the main transcript; None when no
    terminal log can be found (then idleness cannot be judged and rotation must not run)."""
    from cimcime import watchdog

    logs = terminal_logs()
    if not logs:
        return None
    files = watchdog.activity_files(logs, session_workdir())
    if transcript is not None and transcript not in files:
        files.append(transcript)
    return files


def _has_marker(path: Path) -> bool:
    """Does the transcript anywhere carry the `--agent cimcime` agent-setting record? Read in chunks
    with an overlap, so a marker anywhere in the file (not only in its head) is found."""
    try:
        with path.open("rb") as fh:
            tail = b""
            while True:
                chunk = fh.read(_CHUNK_BYTES)
                if not chunk:
                    return False
                window = tail + chunk
                if AGENT_MARKER.search(window):
                    return True
                tail = window[-_MARKER_OVERLAP:]
    except OSError:
        return False


def main_transcript(root: Path | None = None) -> Path | None:
    """The most recently written top-level transcript of a `--agent cimcime` session (its
    `agent-setting` record), so a subagent transcript or another session in the same directory (a
    `claude -p` usage refresh, a developer's CLI session) is not mistaken for the channel session.
    None when no transcript carries the marker: then rotation never runs (no fallback)."""
    root = root or transcript_root()
    try:
        files = sorted(root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    return next((f for f in files if _has_marker(f)), None)


def context_tokens(path: Path) -> int | None:
    """Context size of the session's latest model call, as usage_report counts it:
    input_tokens + cache_creation_input_tokens + cache_read_input_tokens of the newest main-thread
    (not isSidechain) assistant record that has usage. Records whose model is `<synthetic>` or whose
    context sum is zero are skipped (an API-error record after a 500k call must not read as 0). A
    compaction boundary after that call wins (its postTokens). None when the session has made no call yet."""
    try:
        lines = path.read_bytes().splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        if b'"usage"' not in raw and b"compact_boundary" not in raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("isSidechain"):
            continue
        if rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
            post = (rec.get("compactMetadata") or {}).get("postTokens")
            if isinstance(post, int):
                return post
            continue
        msg = rec.get("message")
        if rec.get("type") == "assistant" and isinstance(msg, dict) and isinstance(msg.get("usage"), dict):
            if msg.get("model") == "<synthetic>":  # written by Claude Code, not a model call (API errors)
                continue
            u = msg["usage"]
            total = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            if total == 0:  # no real call reads zero context; an older record has the real size
                continue
            return total
    return None


def session_id_of(path: Path) -> str:
    return path.stem


# --- rotation log ------------------------------------------------------------------------------

def _stamp(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def append_log(directory: Path, line: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / LOG_FILE).open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def rotations(directory: Path, include_failed: bool = False) -> list[dict]:
    """Rotations that reached the restart step, oldest first: {at, session, line, failed}. A `rotated`
    line is written before the restart; one followed by `restart-failed` for the same session did not
    restart anything and is left out unless `include_failed` (the cooldown counts the attempt)."""
    try:
        lines = (directory / LOG_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3 or parts[1] not in ("rotated", "restart-failed"):
            continue
        kv = dict(p.split("=", 1) for p in parts[2:] if "=" in p)
        if parts[1] == "restart-failed":
            for r in reversed(out):
                if r["session"] == kv.get("session") and not r["failed"]:
                    r["failed"] = True
                    break
            continue
        try:
            at = datetime.fromisoformat(parts[0].replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        out.append({"at": at, "session": kv.get("session"), "line": line, "failed": False})
    return out if include_failed else [r for r in out if not r["failed"]]


# --- one driver pass ---------------------------------------------------------------------------

def _owner_last_inbound_age(db: Path, now: float) -> float | None:
    """Minutes since the newest inbound message; None when there is none. Raises
    watchdog.MessageLogUnreadable when the log cannot be read (never "no message")."""
    from cimcime.watchdog import _parse, read_messages_checked

    rows = read_messages_checked(db, "SELECT sent_at FROM messages WHERE direction = 'inbound' ORDER BY id DESC")
    if not rows:
        return None
    sent = []  # newest by send time: a backfilled old row has the highest id
    for (at,) in rows:
        try:
            sent.append(_parse(at))
        except ValueError:
            continue
    return (now - (max(sent) if sent else _parse(rows[0][0])).timestamp()) / 60


def tick(
    directory: Path,
    now: float | None = None,
    *,
    dry_run: bool = False,
    settings: Settings | None = None,
    transcript: Callable[[], Path | None] | None = None,
    activity_files: Callable[[], list[Path]] | None = None,
    unanswered: Callable[[], object] | None = None,
    owner_msg_age: Callable[[], float | None] | None = None,
    usage: Callable[[], dict] | None = None,
    running: Callable[[], bool] | None = None,
    restart: Callable[[], bool] | None = None,
    message_db: Path | None = None,
    memory_path: Path | None = None,
) -> tuple[str, bool]:
    """One rotation check. Returns (log fragment, restarted). Inputs are read lazily: while the
    context is below the threshold nothing but the transcript is read. Off (default) or `dry_run`:
    never acts, the fragment says what it would have done."""
    from cimcime import continuity, handoff, memory, message_log, monitor, service, usage_guard, watchdog
    from cimcime.workqueue import WorkQueue

    s = settings or Settings.load()
    now = time.time() if now is None else now
    message_db = message_db or message_log.default_path()
    path = (transcript or main_transcript)()
    if path is None:  # no marked transcript: whose context and idleness would be judged is unknown
        return "never reason=no-cimcime-transcript ctx=unknown", False
    ctx = context_tokens(path)
    sid = session_id_of(path)

    def fragment(v: Verdict) -> str:
        label = v.action
        if v.action == "rotate":
            label = "would-rotate" if (dry_run or not s.enabled) else "rotate"
        text = f"{label} reason={v.reason} ctx={ctx if ctx is not None else 'unknown'}"
        return text + (" ceiling=exceeded" if v.warning else "")

    if ctx is None or ctx < s.threshold_tokens:
        return fragment(decide(Inputs(ctx), s)), False

    work = monitor.session_work(path)
    files = activity_files() if activity_files is not None else session_activity_files(path)
    newest = continuity.newest_activity(files) if files is not None else None
    past = rotations(directory)
    attempts = rotations(directory, include_failed=True)
    queue = WorkQueue(directory)
    try:
        owner_unanswered = bool((unanswered or (lambda: watchdog.oldest_unanswered_checked(message_db)))())
        owner_age = (owner_msg_age or (lambda: _owner_last_inbound_age(message_db, now)))()
        log_readable = True
    except watchdog.MessageLogUnreadable:
        owner_unanswered, owner_age, log_readable = False, None, False
    inputs = Inputs(
        context_tokens=ctx,
        idle_min=None if newest is None else (now - newest) / 60,
        tool_in_flight=len(work["in_flight"]),
        turn_open=bool(work.get("turn_open")),
        activity_resolved=files is not None,
        background_running=len(work["background"]),
        message_log_readable=log_readable,
        owner_unanswered=owner_unanswered,
        owner_msg_age_min=owner_age,
        usage_verdict=(usage or (lambda: usage_guard.check(directory, now)))().get("verdict"),
        service_running=bool((running or service.is_running)()),
        queue_paused=queue.paused(),
        rotated_this_session=any(r["session"] == sid for r in past),
        last_rotation_age_min=(now - attempts[-1]["at"]) / 60 if attempts else None,
    )
    v = decide(inputs, s)
    if v.action != "rotate" or dry_run or not s.enabled:
        return fragment(v), False

    # Rotation: brief first, verified, logged; restart last. Any failure before the restart aborts it.
    mem_path = memory_path or memory.default_path()
    try:
        st = handoff.gather(directory, message_db, path, now, session_id=sid, context_tokens=ctx,
                            outbound_count=s.outbound_count, promise_window_h=s.promise_window_h)
        if st.queue_error:
            raise RuntimeError("queue-unreadable")
        written = handoff.write(mem_path, st, s.brief_max_tokens)
        active = [i["id"] for i in st.queue_items if i["status"] == "active"]
        problem = handoff.verify(mem_path, written["summary_id"], active, expected=written["rendered"])
        if problem:
            raise RuntimeError(problem)
        append_log(directory, f"{_stamp(now)} rotated session={sid} ctx={ctx} brief=summaries#{written['summary_id']}"
                              f" reason={v.reason}")
    except Exception as exc:  # noqa: BLE001 - no restart without a stored, verified brief
        why = re.sub(r"\s+", "-", f"{type(exc).__name__}:{exc}")[:200]
        try:
            append_log(directory, f"{_stamp(now)} aborted session={sid} ctx={ctx} reason={why}")
        except OSError:
            pass
        return f"aborted reason={why} ctx={ctx}", False
    if (restart or service.restart)():
        return f"rotated reason={v.reason} ctx={ctx} brief=summaries#{written['summary_id']}", True
    append_log(directory, f"{_stamp(now)} restart-failed session={sid} ctx={ctx}")
    return f"restart-failed reason={v.reason} ctx={ctx}", False


def status_lines(directory: Path, now: float | None = None, settings: Settings | None = None,
                 transcript: Path | None = None) -> list[str]:
    """For `cimcime status`: context size, threshold, rotation on/off, last rotation; a warning
    line when the context is at or above the ceiling."""
    s = settings or Settings.load()
    now = time.time() if now is None else now
    path = transcript if transcript is not None else main_transcript()
    ctx = context_tokens(path) if path else None
    past = rotations(directory)
    last = "never"
    if past:
        last = f"{_stamp(past[-1]['at'])} ({(now - past[-1]['at']) / 3600:.1f} h ago, session {past[-1]['session']})"
    ctx_text = f"{ctx:,}" if ctx is not None else "unknown"
    mode = "on" if s.enabled else "off, dry-run log only"
    out = [f"context: {ctx_text} tokens (rotation threshold {s.threshold_tokens:,}, rotation {mode}); last rotation: {last}"]
    if ctx is not None and ctx >= s.ceiling_tokens:
        out.append(f"WARNING: context {ctx:,} tokens is above the {s.ceiling_tokens:,} ceiling. Rotation never runs "
                   "through running work or an unanswered owner message; see `rotation=` in continuity.log for why it waits.")
    return out
