"""Durable work queue for the continuity engine (ADR-0018).

A JSON file in the state dir. The orchestrator pulls its next task with `cimcime queue next`
at session start; the continuity driver (cimcime.continuity) wakes an idle session when due
work exists. Mutations take a file lock and write atomically.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: single-writer in practice (one orchestrator, one driver)
    fcntl = None  # type: ignore[assignment]

STALE_CLAIM_S = 60 * 60  # an 'active' claim older than this (and an idle session) is abandoned work


def state_dir() -> Path:
    from cimcime import usage_guard

    return Path(os.environ["CIMCIME_STATE_DIR"]) if os.environ.get("CIMCIME_STATE_DIR") else usage_guard.STATE_DIR


def parse_when(value: str | float | int) -> float:
    """Epoch seconds from an epoch number/string or an ISO-8601 timestamp (naive = UTC)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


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

    def get(self, item_id: int) -> dict | None:
        return next((i for i in self._load()["items"] if i["id"] == item_id), None)

    @staticmethod
    def is_due(item: dict, now: float) -> bool:
        if item["not_before"] is not None and item["not_before"] > now:
            return False
        if item["status"] == "pending":
            return True
        return item["status"] == "active" and now - (item.get("claimed_at") or 0) >= STALE_CLAIM_S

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
            due[0]["status"] = "active"
            due[0]["claimed_at"] = now
            self._save(data)
            return due[0]

    def _get(self, data: dict, item_id: int) -> dict:
        for i in data["items"]:
            if i["id"] == item_id:
                return i
        raise KeyError(f"no queue item {item_id}")

    def done(self, item_id: int, note: str | None = None, now: float | None = None, dropped: bool = False) -> dict:
        """`dropped` marks an item closed because its decision was dropped, not because it was done."""
        with self._locked():
            data = self._load()
            item = self._get(data, item_id)
            item.update(status="done", note=note if note is not None else item.get("note"),
                        done_at=time.time() if now is None else now)
            if dropped:
                item["dropped"] = True
            self._save(data)
            return item

    def defer(self, item_id: int, until: float, note: str | None = None) -> dict:
        """Back to pending with a not_before time; the driver wakes the session after it."""
        with self._locked():
            data = self._load()
            item = self._get(data, item_id)
            item.update(status="pending", not_before=until, claimed_at=None,
                        note=note if note is not None else item.get("note"))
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
