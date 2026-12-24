"""Health check, run every few minutes by the service manager (`cimcime watchdog`).

Restarts the channel service if it has died (or its shell runs on without claude), tells the owner when no
claude stays up, and handles
"alive but not answering": the headless session can sit forever on an interactive prompt with the process alive. If the oldest inbound
Telegram message is unanswered: a prompt on screen -> restart after 3 min; no activity at all for 5 min
and unanswered 15 min -> restart; any recent output/transcript activity = busy = never restart (it would
kill in-flight work), only a one-time alert at 10 min. Background work that shows life (cimcime.background) holds
the idle restart too, until background.over_limit: 30 min, or 45 when the session wrote after the message came.
Once per message; the new session recovers via `unanswered-messages`. A gap in the message ids alone is reported
but restarts nothing here: nobody is known to wait, and the driver wakes an idle session for it.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from cimcime import service
from cimcime.config import channel_log_dir, data_dir
from cimcime.message_log import MessageLog, default_path

ALERT_AFTER_MIN = 10  # unanswered this long: tell the user once (never a restart by itself)
FAST_AFTER_MIN = 3  # unanswered this long AND a permission/password prompt on screen -> restart
IDLE_RESTART_AFTER_MIN = 15  # unanswered this long AND zero activity for IDLE_AFTER_MIN -> restart
IDLE_AFTER_MIN = 5  # no terminal output and no transcript write for this long = idle
NO_CLAUDE_AFTER_S = 180  # the service shell up without claude this long -> down (startcheck.ALIVE_TIMEOUT_S)
NO_CLAUDE_RETRY_S = 3600  # at most one such restart in this time, whether or not the last one helped
STABLE_AGE_S = 60  # a claude this old has survived its start; launchd restarts a crashing one about every 10 s
UNSTABLE_ALERT_S = 600  # no such claude for this long -> tell the owner (a deploy waits ALIVE_TIMEOUT_S = 180)
RECOVERED_S = 600  # a claude this old ends an outage: only then can the next alert follow
# A claude that lives for a minute or more passes for up each time, so new job PIDs are counted too. Planned restarts
# came to 4 in half an hour at most, 11-05..12-22; a repeated deploy makes more of them, but in a few minutes.
STARTS_MAX = 6  # new PIDs within STARTS_WINDOW_S, first to last at least STARTS_SPREAD_S apart -> tell the owner
STARTS_WINDOW_S = 1800
STARTS_SPREAD_S = 600
PASS_GAP_S = 180  # the watchdog runs every minute: a longer gap means it (or the Mac) was not running
KICKSTARTS_MAX = 3  # kickstarts of a job without a PID per outage, then one per NO_CLAUDE_RETRY_S
GAP_RETRY_S = 600  # a notice of a gap that could not be sent is tried again after this long, not every minute
LOG_MAX_BYTES = 20 * 1024 * 1024  # a channel log above this is cut back to its last LOG_KEEP_BYTES
LOG_KEEP_BYTES = 5 * 1024 * 1024
# A session that is still producing output or writing its transcript is WORKING (long research,
# subagents): silence toward the user is not a hang, and a restart would kill that work.
# Terminal captures lose their spaces once cursor-move escapes are stripped ("Entertoconfirm"),
# so every gap is \s*. "enter to confirm" is claude's startup dialogs (Chrome extension, trust).
PROMPT_RE = re.compile(
    r"do\s*you\s*want\s*to\s*proceed|password:|\(y/n\)|\[y/n\]|permission\s*to|allow\s*this"
    r"|esc\s*to\s*cancel|enter\s*to\s*confirm|esc\s*to\s*keep",
    re.I,
)
ACCESS_FILE = Path.home() / ".claude" / "channels" / "telegram" / "access.json"
ENV_FILE = Path.home() / ".claude" / "channels" / "telegram" / ".env"


@dataclass(frozen=True)
class Unanswered:
    chat_id: str
    key: str
    age_min: int


def is_gap(un) -> bool:
    """Only message ids are missing (cimcime.missed): nothing is known to be waiting."""
    return str(getattr(un, "key", "")).startswith("gap:")


def _gap_end(key: str) -> tuple[str, int]:
    """(chat id, last unseen id) of a gap's key, `gap:<chat>:<start>-<end>`."""
    chat, _, ids = key.removeprefix("gap:").rpartition(":")
    return chat, int(ids.split("-")[1])


def gap_is_new(un, state: dict, mark: str) -> bool:
    """Is this gap later than the last one noted under `mark`? A gap stays open until somebody acknowledges it, and
    its start moves when a missing id turns up; its end does not."""
    chat, end = _gap_end(un.key)
    noted = state.get(mark)
    last = noted.get(chat) if isinstance(noted, dict) else None
    return not isinstance(last, int) or end > last


def note_gap(un, state: dict, mark: str) -> None:
    chat, end = _gap_end(un.key)
    noted = state.get(mark)
    state[mark] = {**(noted if isinstance(noted, dict) else {}), chat: end}


def _parse(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _newest_gaps(db: Path, now: datetime, strict: bool) -> list[Unanswered]:
    """The newest unacknowledged id gap of each chat (cimcime.missed), the newest of all last. The newest, because
    each gap counts once (gap_is_new) and an older one must not hide it."""
    from cimcime import missed

    gaps = sorted(missed.check(db, strict=strict),
                  key=lambda x: (_parse(x.next_sent_at) if x.next_sent_at else now, x.end))
    newest = {g.chat_id: g for g in gaps}
    return [Unanswered(g.chat_id, g.key, missed.age_min(g, now)) for g in gaps if newest[g.chat_id] is g]


def _gap_unanswered(db: Path, now: datetime, strict: bool) -> Unanswered | None:
    """No logged inbound message waits, but message ids went unseen: treat the newest gap as an unanswered owner
    message so the watchdog and driver wake a session."""
    gaps = _newest_gaps(db, now, strict)
    return gaps[-1] if gaps else None


def oldest_unanswered(db: Path, now: datetime | None = None) -> Unanswered | None:
    now = now or datetime.now(timezone.utc)
    return _first_unanswered(db, now) or _gap_unanswered(db, now, False)


def _first_unanswered(db: Path, now: datetime) -> Unanswered | None:
    if not db.is_file():
        return None
    now = now or datetime.now(timezone.utc)
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT chat_id, id, direction, sent_at FROM messages ORDER BY id ASC"
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    last_out = max((_parse(r[3]) for r in rows if r[2] == "outbound"), default=None)
    for chat, rid, direction, sent in rows:
        if direction == "inbound" and (last_out is None or _parse(sent) > last_out):
            return Unanswered(str(chat), str(rid), int((now - _parse(sent)).total_seconds() // 60))
    return None


class MessageLogUnreadable(Exception):
    """The message log is missing, locked or not a database: "no message" cannot be concluded."""


READ_TIMEOUT_S = 1.0  # a reader that must decide something waits this long for a writer's lock


def read_messages_checked(db: Path, sql: str) -> list[tuple]:
    """Rows of a read-only query on the message log; raises MessageLogUnreadable instead of returning
    nothing when the file is missing or cannot be read."""
    if not db.is_file():
        raise MessageLogUnreadable(f"not found: {db}")
    try:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=READ_TIMEOUT_S)
    except sqlite3.Error as exc:
        raise MessageLogUnreadable(f"{type(exc).__name__}: {exc}") from exc
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.Error as exc:
        raise MessageLogUnreadable(f"{type(exc).__name__}: {exc}") from exc
    finally:
        conn.close()


def oldest_unanswered_checked(db: Path, now: datetime | None = None) -> Unanswered | None:
    """oldest_unanswered for callers that must not read "could not read" as "no message" (session
    rotation): None only when the log was read and holds no unanswered inbound message."""
    now = now or datetime.now(timezone.utc)
    rows = read_messages_checked(db, "SELECT chat_id, id, direction, sent_at FROM messages ORDER BY id ASC")
    last_out = max((_parse(r[3]) for r in rows if r[2] == "outbound"), default=None)
    for chat, rid, direction, sent in rows:
        if direction == "inbound" and (last_out is None or _parse(sent) > last_out):
            return Unanswered(str(chat), str(rid), int((now - _parse(sent)).total_seconds() // 60))
    return _gap_unanswered(db, now, True)


def decide(age_min: int, key: str, state: dict, signal: str | None = None) -> tuple[bool, bool]:
    """Return (alert, restart). Restart only for a prompt (fast) or confirmed idleness (slower).

    signal None means busy/unknown: never restart, however long the message has waited.
    """
    due = (signal == "prompt" and age_min >= FAST_AFTER_MIN) or (
        signal == "idle" and age_min >= IDLE_RESTART_AFTER_MIN
    )
    restart = due and state.get("restarted") != key
    alert = (restart or age_min >= ALERT_AFTER_MIN) and state.get("notified") != key
    return alert, restart


def activity_files(out_files: list[Path], workdir: Path | None = None) -> list[Path]:
    """Terminal output files plus the newest session transcript under ~/.claude/projects."""
    files = list(out_files)
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(workdir or Path.cwd()))
    root = Path.home() / ".claude" / "projects" / slug
    try:
        newest = max((p for p in root.rglob("*.jsonl")), key=lambda p: p.stat().st_mtime, default=None)
    except OSError:
        newest = None
    if newest:
        files.append(newest)
    return files


def stuck_signal(out_file: Path | list[Path], now: datetime | None = None) -> str | None:
    """Return why the session looks stuck ('prompt' or 'idle'), or None if busy/unknown.

    Busy = ANY watched file (terminal output, session transcript) changed within IDLE_AFTER_MIN.
    A session frozen on a dialog or password prompt goes silent with the dialog text on screen.
    """
    files = out_file if isinstance(out_file, list) else [out_file]
    now = now or datetime.now(timezone.utc)
    newest, text = None, ""
    for f in files:
        try:
            m = datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)
            if f.suffix != ".jsonl":
                raw = f.read_bytes()[-4000:].decode("utf-8", "ignore")
                text = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", raw)
        except OSError:
            continue
        newest = m if newest is None or m > newest else newest
    if newest is None or (now - newest).total_seconds() / 60 < IDLE_AFTER_MIN:
        return None
    return "prompt" if PROMPT_RE.search(text) else "idle"


def owner_chat_id() -> str | None:
    """First allowlisted Telegram chat, for alerts not tied to an unanswered message."""
    try:
        ids = json.loads(ACCESS_FILE.read_text(encoding="utf-8")).get("allowFrom") or []
        return str(ids[0]) if ids else None
    except (OSError, ValueError):
        return None


def screen_prompt_alert(signal: str | None, state: dict, key: str) -> bool:
    """Alert once per stall when a prompt is on screen, even with no unanswered message.

    A session blocked at boot never logs the inbound message, so the unanswered-message
    path is blind to it (2026-11-24 power-cut incident).
    """
    return signal == "prompt" and state.get("screen_alert") != key


def service_down_alert(svc: str, state: dict, key: str) -> bool:
    """Alert once per outage when the service is down and a restart did not bring it back.

    Boot-stall case: after a power cut the service can fail to come up (or sit behind a macOS
    dialog nobody can see). The unanswered-message path cannot see that, so tell the owner.
    Only alerts when the restart also failed on the previous run (~1 min earlier), so a planned
    restart (launchctl unload/load leaves the job briefly unloaded) does not raise a false alarm.
    """
    return svc == "restart-failed" and state.get("down_seen") == key and state.get("down_alert") != key


def read_token() -> str | None:
    try:
        text = ENV_FILE.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"^TELEGRAM_BOT_TOKEN=(.*)$", text, re.M)
    return m.group(1).strip().strip("\"'") if m else None


def send_alert(token: str, chat_id: str, text: str) -> bool:
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    try:
        response = urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=10)
    except (OSError, http.client.HTTPException):
        return False
    try:
        answer = response.read()
    except (OSError, http.client.HTTPException):
        return True  # the status said Telegram took it: sending it again would repeat it
    _mark_own(chat_id, answer)
    return True


def _mark_own(chat_id: str, answer: bytes) -> None:
    """Note the id of a notice just sent, or it looks like a missed message. Not as an outbound row: that would count
    as an answer to a waiting message. The notice is out, so nothing here may fail it."""
    try:
        message_id = json.loads(answer)["result"]["message_id"]
        if isinstance(message_id, int) and default_path().is_file():  # an empty new log would read as "nobody waits"
            log = MessageLog(default_path())
            try:
                log.mark_seen(str(chat_id), [str(message_id)])
            finally:
                log.close()
    except Exception:  # noqa: BLE001
        pass


def api_ok(token: str | None) -> bool:
    if not token:
        return False
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getMe", timeout=10).read()
        return True
    except (OSError, http.client.HTTPException):
        return False


def trim_channel_logs() -> None:
    """Keep the live session's logs under LOG_MAX_BYTES. Cut in place: launchd holds the file open for
    append, so a renamed file would go on growing. The mtime is put back, because it is read as activity."""
    for f in (channel_log_dir() / f"launchd-telegram-channel.{ext}" for ext in ("out", "err")):
        try:
            st = f.stat()
            if st.st_size <= LOG_MAX_BYTES:
                continue
            with f.open("rb") as fh:
                fh.seek(-LOG_KEEP_BYTES, os.SEEK_END)
                tail = fh.read()
            with f.open("ab") as fh:
                fh.truncate(0)
                fh.write(tail)
            os.utime(f, (st.st_atime, st.st_mtime))
        except OSError:
            continue


def claude_gone(state: dict, now: float) -> str | None:
    """Second line behind launchd's KeepAlive: None while a session runs under the service shell, `no-claude`
    within the grace, `restart` when one is due, `restart-failed` when the last one did not help."""
    from cimcime import startcheck

    try:
        pid = startcheck.sessionless_shell()
    except Exception:  # noqa: BLE001 - this check must not stop the others
        return None
    if pid is None:
        state.pop("no_claude", None)
        return None
    seen = state.get("no_claude")
    since = _number(seen.get("since")) if isinstance(seen, dict) and seen.get("pid") == pid else None
    if since is None or since > now:  # a new shell gets its own grace
        since = now
        state["no_claude"] = {"pid": pid, "since": now}
    if now - since < NO_CLAUDE_AFTER_S:
        return "no-claude"
    last = _number(state.get("no_claude_restart_at"))
    return "restart-failed" if last is not None and 0 <= now - last < NO_CLAUDE_RETRY_S else "restart"


def _number(value) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def unstable_for_s(state: dict, now: float) -> tuple[float, int | None, bool]:
    """(seconds since a claude at least STABLE_AGE_S old was last seen, its age now, did passes run until now).

    A claude that crashes at every start gets a new shell, or no PID, at each pass, so neither is_running nor
    claude_gone notices it. The count starts again when nothing can be concluded: the process list was
    unreadable, or no pass ran for a while (the Mac slept, the watchdog was off)."""
    from cimcime import startcheck

    try:
        age = startcheck.session_age_s()
    except Exception:  # noqa: BLE001 - this check must not stop the others
        age = None
    last_pass, ok_at = _number(state.get("watch_at")), _number(state.get("claude_ok_at"))
    state["watch_at"] = now
    watched = last_pass is not None and 0 <= now - last_pass <= PASS_GAP_S
    if age is None or age >= STABLE_AGE_S or not watched or ok_at is None or ok_at > now:
        state["claude_ok_at"] = ok_at = now
    return now - ok_at, age, watched


def start_loop(state: dict, now: float, watched: bool, job: tuple[bool, int | None] | None) -> int:
    """How often the job got a new PID lately when that is too often, else 0. The first PID seen, also after a time
    without passes, is not a new one."""
    pid, starts = job[1] if job else None, state.get("job_starts")
    starts = [t for t in starts if _number(t) is not None and 0 <= now - t < STARTS_WINDOW_S] if isinstance(starts, list) else []
    if not watched:
        starts = []
        state.pop("job_pid", None)
    if pid is not None:
        if state.get("job_pid") not in (None, pid):
            starts.append(now)
        state["job_pid"] = pid
    state["job_starts"] = starts
    return len(starts) if len(starts) >= STARTS_MAX and starts[-1] - starts[0] >= STARTS_SPREAD_S else 0


def recovered(state: dict, now: float, up: bool, age: int | None) -> bool:
    """Has claude, or the service where the age cannot be told, been up for RECOVERED_S?"""
    since = _number(state.get("up_since"))
    if not up:
        state.pop("up_since", None)
    elif since is None or since > now:
        state["up_since"] = since = now
    return up and (age if age is not None else now - since) >= RECOVERED_S


def message_hold(state: dict, now: float, age_min: int, files: list[Path]) -> str | None:
    """Why the restart for a message unanswered for `age_min` has to wait, None when it may go ahead."""
    from cimcime import background as bg

    try:
        evidence = bg.gather()
    except Exception:  # noqa: BLE001 - judged as unreadable, for a limited time
        evidence = bg.Evidence(readable=False)
    written = [bg._mtime(f) for f in files if f.suffix == ".jsonl"] or [bg._mtime(f) for f in files]
    silent_since = max(written, default=now)
    try:
        main_at = bg.main_write_at()
    except Exception:  # noqa: BLE001 - this check must not stop the others
        main_at = None
    over = bg.over_limit(now, silent_since if main_at is None else main_at, age_min * 60)
    return bg.check(evidence, silent_since, state, now, over)[0]


def kickstart(state: dict, now: float) -> str:
    """Start a job that has no PID, KICKSTARTS_MAX times per outage and then hourly: launchd retries by itself."""
    past = state.get("kickstarts")
    past = [t for t in past if _number(t) is not None] if isinstance(past, list) else []
    if len(past) >= KICKSTARTS_MAX and 0 <= now - past[-1] < NO_CLAUDE_RETRY_S:
        return "down"
    state["kickstarts"] = [*past, now][-KICKSTARTS_MAX:]
    return "restarted" if service.restart() else "restart-failed"


def run_once() -> str:
    from cimcime import startcheck
    from cimcime.rotation import terminal_logs

    logs = data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    state_file = logs / "stuck.state.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state = state if isinstance(state, dict) else {}

    before, now = json.dumps(state), time.time()
    unstable_s, age, watched = unstable_for_s(state, now)
    up = age is None or age >= STABLE_AGE_S
    try:
        job = startcheck.job()
    except Exception:  # noqa: BLE001 - this check must not stop the others
        job = None
    starts = start_loop(state, now, watched, job)
    if not service.is_running():
        svc, up = kickstart(state, now), False
    else:
        svc = claude_gone(state, now) or "ok"
        if svc == "restart":
            svc = "restart-failed"
            if service.restart():
                svc = "restarted"
                state["no_claude_restart_at"] = now
        if up:
            state.pop("kickstarts", None)
        if svc == "ok" and (starts or not up and unstable_s >= NO_CLAUDE_AFTER_S):
            svc = "no-stable-claude"
    well = recovered(state, now, up, age)
    if well:
        starts, state["job_starts"] = 0, []
    # Say what happens next only when launchd was readable: an unloaded job is not started again by anybody.
    ahead = "" if job is None else " launchd keeps trying." if job[0] else (
        " Its launchd job is not loaded, so nothing starts it by itself.")

    token = read_token()
    chat0 = owner_chat_id()
    if token and chat0 and service_down_alert(svc, state, "down"):
        send_alert(token, chat0, "Cimcime's channel service is down and the automatic restart failed or did not help. "
                   "It may be blocked at boot (e.g. a macOS permission dialog on the computer that runs Cimcime)."
                   + (ahead if job and not job[0] else ""))
        state["down_alert"] = "down"
    elif token and chat0 and (starts or unstable_s >= UNSTABLE_ALERT_S) and not state.get("down_alert"):
        # No restart: launchd already retries, another one would only add to the loop.
        what = (f"Cimcime does not stay up: claude started {starts} times in the last {STARTS_WINDOW_S // 60} min and "
                "stopped again." if starts and unstable_s < UNSTABLE_ALERT_S else
                f"Cimcime is not running: no claude has stayed up for {unstable_s / 60:.0f} min."
                + ("" if job and not job[0] else " It seems to have stopped at every start."))
        if send_alert(token, chat0, f"{what}{ahead} It needs a look on the computer that runs Cimcime."):
            state["down_alert"] = "down"
    elif svc == "restart-failed" and state.get("down_seen") != "down":
        state["down_seen"] = "down"  # first failed run: wait one more run before alerting
    elif up and svc != "restart-failed" and "no_claude" not in state:
        state.pop("down_seen", None)
        if well:
            state.pop("down_alert", None)  # recovered: re-arm
    if json.dumps(state) != before:
        state_file.write_text(json.dumps(state), encoding="utf-8")
    api = "ok" if api_ok(token) else "FAIL"

    stuck = "none"
    from cimcime import arrivals

    arrived = arrivals.ingest_quietly()
    un = oldest_unanswered(default_path())
    outs = terminal_logs()
    files = activity_files(outs)
    signal = stuck_signal(files)
    if un and not is_gap(un):
        hold = None
        if signal == "idle" and un.age_min >= ALERT_AFTER_MIN and state.get("restarted") != un.key:
            hold = message_hold(state, now, un.age_min, files)
        alert, restart = decide(un.age_min, un.key, state, None if hold else signal)
        stuck = "held" if hold else stuck
        if alert and token:
            send_alert(token, un.chat_id, (
                f"Cimcime has not answered your message for {un.age_min} min (stuck signal: "
                f"{signal or 'busy'}). "
                + ("Restarting now." if restart else
                   "It has background work running that a restart would kill. If the session stays silent it is restarted "
                   "when that ends, at the latest 45 min after your message." if hold else "It is still working, not restarting." if signal is None else "Will restart if it stays idle.")))
            state["notified"] = un.key
            stuck = "alerted"
        if restart:
            stuck = "restarted" if service.restart() else "restart-failed"
            state["restarted"] = un.key
        state_file.write_text(json.dumps(state), encoding="utf-8")

    else:
        tried = _number(state.get("gap_tried_at"))
        waits = tried is not None and 0 <= now - tried < GAP_RETRY_S
        gaps = []
        if un and token and not waits:
            others = _newest_gaps(default_path(), datetime.now(timezone.utc), False)
            gaps = [un, *(g for g in others if g.chat_id != _gap_end(un.key)[0])]
        results = []
        for gap in gaps:  # every chat with a gap hears of its own
            if not (gap_is_new(gap, state, "gap_told") and decide(gap.age_min, gap.key, state)[0]):
                continue
            sent = send_alert(token, gap.chat_id, "Some Telegram message ids were never seen, so a message of yours may not have "
                       f"arrived (about {gap.age_min} min ago). If you sent something without an answer, please send it again.")
            if sent:
                note_gap(gap, state, "gap_told")
            results.append(sent)
        if results:
            if all(results):
                state.pop("gap_tried_at", None)
            else:
                state["gap_tried_at"] = now
            stuck = "alerted-gap" if all(results) else "gap-alert-failed"
            state_file.write_text(json.dumps(state), encoding="utf-8")
        try:
            key = f"{outs[-1].stat().st_mtime:.0f}" if outs else "none"
        except OSError:  # the installer moved it away in between
            key = "none"
        chat = owner_chat_id()
        if token and chat and screen_prompt_alert(signal, state, key):
            send_alert(token, chat, "Cimcime's session shows a permission/confirmation prompt and has gone "
                       "quiet. It may be waiting for a manual yes on the computer that runs Cimcime.")
            state["screen_alert"] = key
            stuck = "alerted-prompt"
            state_file.write_text(json.dumps(state), encoding="utf-8")

    trim_channel_logs()
    line = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} service={svc} telegram_api={api} stuck={stuck}{arrived}"
    log = logs / "health.log"
    with log.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    lines = log.read_text(encoding="utf-8").splitlines()
    if len(lines) > 5000:
        log.write_text("\n".join(lines[-2000:]) + "\n", encoding="utf-8")
    return line
