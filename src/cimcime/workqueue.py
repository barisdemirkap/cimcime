"""Durable work queue for the continuity engine (ADR-0018).

A JSON file in the state dir. The orchestrator pulls its next task with `cimcime queue next`
at session start; the continuity driver (cimcime.continuity) wakes an idle session when due
work exists. Mutations take a file lock and write atomically.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: single-writer in practice (one orchestrator, one driver)
    fcntl = None  # type: ignore[assignment]

LEDGER_FILE = "queue-ledger.jsonl"
LEDGER_TASK_CHARS = 120
STALL_AFTER_S = 30 * 60  # a due item unclaimed this long counts as lost time (stall alarm, ledger summary)
STALE_CLAIM_S = 60 * 60  # an 'active' claim older than this (and an idle session) is abandoned work
# ADR-0023: blocked on the owner. Never due (so never claimed by `next`, never nudged, never a stall), shown
# apart in `queue list` and `status`. Old code reads it as a non-done, never-due item, so queue.json stays
# compatible both ways.
AWAITING_OWNER = "awaiting_owner"


def state_dir() -> Path:
    from cimcime import usage_guard

    return Path(os.environ["CIMCIME_STATE_DIR"]) if os.environ.get("CIMCIME_STATE_DIR") else usage_guard.STATE_DIR


_RELATIVE = re.compile(r"^\+(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m(?:in)?)?(?:(\d+)s)?$")
_CLOCK = re.compile(r"^(\d{1,2}):(\d{2})\s*(TR|local)$", re.IGNORECASE)
# Europe/Istanbul is UTC+3 all year (no DST since 2016), and a fixed offset needs no tz database (Windows has none
# without the tzdata package).
TURKEY_TZ = timezone(timedelta(hours=3), "TR")


def parse_when(value: str | float | int, now: float | None = None) -> float:
    """Epoch seconds from an epoch number/string, an ISO-8601 timestamp (naive = UTC), a relative time
    (`+30m`, `+2h`, `+1h30m`, `+1d`, `+45s`) or a clock time, the next one to come: `21:30 local` in the owner's
    time zone (config.owner_timezone), `21:30 TR` in Turkey."""
    text = str(value).strip()
    if not text.startswith("+"):  # "+5" is no epoch: a relative time missing its unit
        try:
            return float(value)
        except (TypeError, ValueError):
            pass
    now = time.time() if now is None else now
    rel = _RELATIVE.match(text)
    if rel and any(rel.groups()):
        d, h, m, s = (int(g or 0) for g in rel.groups())
        return now + d * 86400 + h * 3600 + m * 60 + s
    clock = _CLOCK.match(text)
    if clock:
        hh, mm = int(clock.group(1)), int(clock.group(2))
        if hh > 23 or mm > 59:
            raise ValueError(f"not a clock time: {text!r}")
        zone = TURKEY_TZ
        if clock.group(3).lower() == "local":
            from cimcime.config import owner_timezone

            zone, _, warning = owner_timezone()
            if warning:  # a guessed zone would run the item at a wrong hour
                raise ValueError(f"the owner's time zone is not usable: {warning}")
        local = datetime.fromtimestamp(now, zone)  # zone None: naive, in the computer's own zone
        target = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target.timestamp() <= now:
            target += timedelta(days=1)
        return target.timestamp()
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def merge_note(old: str | None, note: str | None, append: bool) -> str | None:
    """The note a write leaves: `note` replaces it (None keeps the old one); with `append` it goes after the
    old note, separated by ' | ', so a fresh session sees the whole trail."""
    if note is None:
        return old
    if append and old:
        return f"{old} | {note}"
    return note


class QueueCorrupt(RuntimeError):
    """queue.json exists but cannot be read; nothing may overwrite it."""


class WorkQueue:
    def __init__(self, directory: Path | None = None):
        self.dir = directory or state_dir()
        self.path = self.dir / "queue.json"

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            data.setdefault("paused", False)
            data.setdefault("next_id", 1)
            data.setdefault("items", [])
            for item in data["items"]:  # fields added after ADR-0018 (additive; old items get defaults)
                item.setdefault("source", "unknown")
                item.setdefault("decision_id", None)
            return data
        except FileNotFoundError:
            return {"paused": False, "next_id": 1, "items": []}
        except (OSError, ValueError) as e:
            # Fail loud: an unreadable queue must never be replaced by an empty one on the next save.
            backup = self.path.with_name(f"queue.json.corrupt-{int(time.time())}")
            try:
                shutil.copy2(self.path, backup)
            except OSError:
                pass
            raise QueueCorrupt(f"{self.path} unreadable ({e}); copy kept at {backup}") from e

    def _save(self, data: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    @contextlib.contextmanager
    def _locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / "queue.lock", "w") as lock:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    # -- reads -------------------------------------------------------------
    def snapshot(self) -> dict:
        return self._load()

    def paused(self) -> bool:
        return bool(self._load()["paused"])

    def list(self, include_done: bool = False) -> list[dict]:
        items = self._load()["items"]
        return items if include_done else [i for i in items if i["status"] != "done"]

    def awaiting(self) -> list[dict]:
        return [i for i in self._load()["items"] if i["status"] == AWAITING_OWNER]

    def get(self, item_id: int) -> dict | None:
        return next((i for i in self._load()["items"] if i["id"] == item_id), None)

    @staticmethod
    def is_due(item: dict, now: float) -> bool:
        if item["not_before"] is not None and item["not_before"] > now:
            return False
        if item["status"] == "pending":
            return True
        return item["status"] == "active" and now - (item.get("claimed_at") or 0) >= STALE_CLAIM_S

    @staticmethod
    def due_at(item: dict, now: float) -> float:
        """When the item became due: not_before, else creation; a stale 'active' claim is due one stale window after it.
        A released item (ADR-0023) is due no earlier than its release: the time spent awaiting the owner is not
        lost time, so the ledger, the `queue wait` line and the stall alarm do not count it."""
        if item["status"] == "active":
            return (item.get("claimed_at") or 0) + STALE_CLAIM_S
        base = item["not_before"] if item["not_before"] is not None else item.get("created_at") or now
        released = item.get("released_at")
        return max(base, released) if isinstance(released, (int, float)) else base

    def due(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        due = [i for i in self._load()["items"] if self.is_due(i, now)]
        return sorted(due, key=lambda i: (-i["priority"], i["id"]))

    # -- writes ------------------------------------------------------------
    def add(self, task: str, priority: int = 0, not_before: float | None = None,
            project: str | None = None, now: float | None = None, source: str | None = None,
            decision_id: int | None = None) -> dict:
        """`source` is provenance only (e.g. 'owner:m2309', 'cimcime', 'agent:<name>'), never enforced.
        `decision_id` binds the item to an open decision (ADR-0019)."""
        with self._locked():
            data = self._load()
            item = {"id": data["next_id"], "task": task, "priority": priority, "project": project,
                    "not_before": not_before, "status": "pending", "created_at": time.time() if now is None else now,
                    "claimed_at": None, "note": None, "source": source or "unknown", "decision_id": decision_id}
            data["next_id"] += 1
            data["items"].append(item)
            self._save(data)
            return item

    def next(self, now: float | None = None) -> dict | None:
        """Claim the highest-priority due item (marks it active). None when paused or nothing is due."""
        now = time.time() if now is None else now
        with self._locked():
            data = self._load()
            if data["paused"]:
                return None
            due = sorted((i for i in data["items"] if self.is_due(i, now)), key=lambda i: (-i["priority"], i["id"]))
            if not due:
                return None
            item = due[0]
            due_at = self.due_at(item, now)
            item["status"] = "active"
            item["claimed_at"] = now
            self._save(data)
            self._ledger_append(item, due_at, now)
            return item

    def _ledger_append(self, item: dict, due_at: float, now: float) -> None:
        """Lost-time ledger: one row per claim. Must never block claiming work."""
        try:
            row = {"id": item["id"], "task": str(item["task"])[:LEDGER_TASK_CHARS], "due_at": due_at,
                   "claimed_at": now, "wait_s": max(0, int(now - due_at))}
            with (self.dir / LEDGER_FILE).open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        except Exception:  # noqa: BLE001 - the claim is already saved; a ledger failure must not lose the item
            pass

    def _get(self, data: dict, item_id: int) -> dict:
        for i in data["items"]:
            if i["id"] == item_id:
                return i
        raise KeyError(f"no queue item {item_id}")

    def done(self, item_id: int, note: str | None = None, now: float | None = None, dropped: bool = False,
             append: bool = False) -> dict:
        """`dropped` marks an item closed because its decision was dropped, not because it was done.
        `append` adds `note` after the existing note instead of replacing it (also on defer/await/release)."""
        with self._locked():
            data = self._load()
            item = self._get(data, item_id)
            item.update(status="done", note=merge_note(item.get("note"), note, append),
                        done_at=time.time() if now is None else now)
            item.pop("awaiting_since", None)
            if dropped:
                item["dropped"] = True
            self._save(data)
            return item

    def defer(self, item_id: int, until: float, note: str | None = None, append: bool = False) -> dict:
        """Back to pending with a not_before time; the driver wakes the session after it.
        An item awaiting the owner is refused: only `release` un-parks it (ADR-0023)."""
        with self._locked():
            data = self._load()
            item = self._get(data, item_id)
            if item["status"] == AWAITING_OWNER:
                raise ValueError(f"queue item {item_id} is {AWAITING_OWNER}; only `queue release {item_id}` "
                                 "un-parks it (after the owner answered)")
            item.update(status="pending", not_before=until, claimed_at=None,
                        note=merge_note(item.get("note"), note, append))
            self._save(data)
            return item

    def await_owner(self, item_id: int, note: str | None = None, now: float | None = None,
                    append: bool = False) -> dict:
        """Park an open item until the owner answers (ADR-0023). A done item cannot be parked. Parking an
        item that is already awaiting keeps its original `awaiting_since`, so its age keeps counting."""
        with self._locked():
            data = self._load()
            item = self._get(data, item_id)
            if item["status"] == "done":
                raise ValueError(f"queue item {item_id} is done")
            since = item.get("awaiting_since") if item["status"] == AWAITING_OWNER else None
            item.update(status=AWAITING_OWNER, claimed_at=None,
                        awaiting_since=since if isinstance(since, (int, float)) else (time.time() if now is None else now),
                        note=merge_note(item.get("note"), note, append))
            self._save(data)
            return item

    def release(self, item_id: int, note: str | None = None, now: float | None = None,
                append: bool = False) -> dict:
        """The owner answered: an awaiting item goes back to pending (due at once unless not_before is later).
        `released_at` makes `due_at` start at the release, not at creation."""
        with self._locked():
            data = self._load()
            item = self._get(data, item_id)
            if item["status"] != AWAITING_OWNER:
                raise ValueError(f"queue item {item_id} is {item['status']}, not {AWAITING_OWNER}")
            item.update(status="pending", claimed_at=None, released_at=time.time() if now is None else now,
                        note=merge_note(item.get("note"), note, append))
            item.pop("awaiting_since", None)
            self._save(data)
            return item

    def defer_due(self, until: float, now: float | None = None) -> int:
        """Push every currently due item's not_before to `until` (usage window). Returns the count."""
        now = time.time() if now is None else now
        with self._locked():
            data = self._load()
            n = 0
            for i in data["items"]:
                if self.is_due(i, now):
                    i.update(status="pending", not_before=until, claimed_at=None)
                    n += 1
            if n:
                self._save(data)
            return n

    def set_paused(self, paused: bool) -> None:
        with self._locked():
            data = self._load()
            data["paused"] = paused
            self._save(data)


STALE_AWAITING_S = 24 * 3600  # an ask older than this is flagged in `status` and `queue list` (ADR-0023)


def awaiting_age(item: dict, now: float) -> str | None:
    """'awaiting 26h' style age of an awaiting item, with ' (stale)' past STALE_AWAITING_S; None if unknown."""
    since = item.get("awaiting_since")
    if not isinstance(since, (int, float)):
        return None
    s = max(0.0, now - since)
    age = f"{int(s // 60)} min" if s < 3600 else f"{int(s // 3600)}h" if s < 72 * 3600 else f"{int(s // 86400)}d"
    return f"awaiting {age}" + (" (stale)" if s > STALE_AWAITING_S else "")


def ledger_rows(directory: Path | None = None, days: float = 7, now: float | None = None) -> list[dict]:
    """Ledger rows claimed in the last `days` days; unreadable or malformed lines are skipped."""
    now = time.time() if now is None else now
    try:
        lines = ((directory or state_dir()) / LEDGER_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
            claimed, wait = float(row["claimed_at"]), float(row["wait_s"])
        except (ValueError, KeyError, TypeError):
            continue
        if now - claimed <= days * 86400:
            rows.append({**row, "wait_s": wait})
    return rows


def ledger_summary(directory: Path | None = None, days: float = 7, now: float | None = None) -> str:
    """One line for `cimcime status`: items claimed, median and max wait, how many waited over 30 min."""
    waits = sorted(r["wait_s"] for r in ledger_rows(directory, days, now))
    label = f"queue wait (last {days:g}d)"
    if not waits:
        return f"{label}: no items claimed"
    mid = len(waits) // 2
    median = waits[mid] if len(waits) % 2 else (waits[mid - 1] + waits[mid]) / 2
    over = sum(1 for w in waits if w > STALL_AFTER_S)
    return f"{label}: {len(waits)} claimed, median {median / 60:.0f} min, max {waits[-1] / 60:.0f} min, {over} waited over 30 min"
