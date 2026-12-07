"""Spike S6, the enable-then-rollback drill (memory plan section 9), on the NON-live drill unit only.

`cimcime service drill --dir <scratch>`: install the drill unit in legacy and save its render; set mode
`compact`; install and restart; check with `launchctl print` and the process arguments that `--autocompact`
and the three hooks are present and the session reaches its first turn; set mode `legacy`; install and
restart; check the rendered unit is byte-identical to the saved one and the session starts; uninstall.
Every command, output and the diff go to `<dir>/drill.log`, copied to `<state>/drills/rollback-<date>.log`.

It never touches com.cimcime.telegram-channel: install_drill refuses any label but the drill's.
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from cimcime import service

AGENT_FILE = """---
name: cimcime
description: Drill stand-in for the cimcime agent (spike S6). Never used by the live service.
tools: []
---
You are a drill session started by `cimcime service drill`. Reply with the single word ready. Do nothing else.
"""
HOOK_MARKERS = ("memory-snapshot --hook", "memory-compact --hook", "handoff --latest --hook")


def _slug(path: Path) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def first_turn_seen(workdir: Path, since: float, projects: Path | None = None) -> bool:
    """A NEW session (its first record is at or after `since`) started in `workdir` holds an assistant
    record. The previous session's transcript can be touched when it is killed, so mtime is not enough."""
    import json

    root = (projects or Path.home() / ".claude" / "projects") / _slug(workdir)
    for f in root.glob("*.jsonl") if root.is_dir() else []:
        try:
            if f.stat().st_mtime < since:
                continue
            first, assistant = None, False
            for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                ts = rec.get("timestamp") if isinstance(rec, dict) else None
                if ts and first is None:
                    first = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
                assistant = assistant or rec.get("type") == "assistant"
            if first is not None and first >= since and assistant:
                return True
        except (OSError, ValueError):
            continue
    return False


def _write_config(root: Path, mode: str, hard: int) -> None:
    text = f'[memory]\nmode = "{mode}"\n' + (f"hard_tokens = {hard}\n" if hard else "")
    (root / "cimcime.toml").write_text(text, encoding="utf-8")


def rollback_drill(root: Path, base: service.Spec, *, run: Callable | None = None,
                   wait_turn: Callable[[Path, float], bool] | None = None, process_args: Callable[[], str] | None = None,
                   timeout_s: float = 180, hard_tokens: int = 150_000, agents_dir: Path | None = None,
                   log_dir: Path | None = None, clock: Callable[[], float] = time.time) -> tuple[bool, Path]:
    run = run or service._run
    wait_turn = wait_turn or _wait(timeout_s)
    process_args = process_args or _process_args
    root.mkdir(parents=True, exist_ok=True)
    (root / "state").mkdir(exist_ok=True)
    agent = root / "work" / ".claude" / "agents" / "cimcime.md"
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text(AGENT_FILE, encoding="utf-8")
    log: list[str] = [f"rollback drill {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} root={root} label={service.DRILL_LABEL}"]
    checks: list[tuple[str, bool]] = []

    def note(line: str) -> None:
        log.append(line)

    def logged_run(cmd, check=True):
        res = run(cmd, check=check)
        out = (getattr(res, "stdout", "") or "") + (getattr(res, "stderr", "") or "")
        note(f"$ {' '.join(cmd)}  -> rc={getattr(res, 'returncode', '?')}" + (f"\n{out.strip()[:4000]}" if out.strip() else ""))
        return res

    def step(mode: str, hard: int) -> str:
        _write_config(root, mode, hard)
        # read the mode the way `service install` does, from the drill's own config only
        saved = {k: os.environ.pop(k, None) for k in ("CIMCIME_CONFIG", "CIMCIME_MEMORY_MODE")}
        os.environ["CIMCIME_CONFIG"] = str(root / "cimcime.toml")
        try:
            m, h = service.memory_settings()
        finally:
            os.environ.pop("CIMCIME_CONFIG", None)
            os.environ.update({k: v for k, v in saved.items() if v is not None})
        spec = service.drill_spec(base, root, memory_mode=m, hard_tokens=h)
        note(f"== mode {m} hard_tokens {h}: config {(root / 'cimcime.toml').read_text().strip()!r}")
        start = clock()
        path = service.install_drill(spec, agents_dir=agents_dir, run=logged_run)
        restarted = service.restart_drill(run=logged_run)
        note(f"installed {path}; kickstart {'ok' if restarted else 'FAILED'}")
        turn = wait_turn(spec.workdir, start)
        checks.append((f"{m}: session reached its first turn", turn))
        note(f"first turn: {turn}")
        return path.read_text(encoding="utf-8")

    ok = False
    try:
        legacy = step("legacy", 0)
        (root / "legacy-render.plist").write_text(legacy, encoding="utf-8")
        compact = step("compact", hard_tokens)
        printed = logged_run(["launchctl", "print", f"gui/{os.getuid()}/{service.DRILL_LABEL}"], check=False)
        text = getattr(printed, "stdout", "") or ""
        flag = re.compile(rf"--autocompact'?\s+'?{hard_tokens}\b")  # shell-quoted in the plist, bare in ps
        checks.append(("compact: launchctl print shows --autocompact", bool(flag.search(text))))
        checks.append(("compact: launchctl print shows the three hooks", all(h in text for h in HOOK_MARKERS)))
        args = process_args()
        note(f"process args (compact): {args[:600]}")
        checks.append(("compact: process runs with --autocompact", bool(flag.search(args))))
        checks.append(("compact: process carries the three hooks", all(h in args for h in HOOK_MARKERS)))
        checks.append(("compact render differs from legacy", compact != legacy))
        back = step("legacy", 0)
        same = back == legacy
        diff = "".join(difflib.unified_diff(legacy.splitlines(True), back.splitlines(True), "legacy", "rollback"))
        note("rollback render vs saved legacy render: " + ("byte-identical" if same else "DIFFERENT\n" + diff))
        checks.append(("rollback render byte-identical to legacy", same))
        ok = all(v for _, v in checks)
    except Exception as exc:  # noqa: BLE001 - the drill reports, then always uninstalls
        note(f"ERROR {type(exc).__name__}: {exc}")
    finally:
        try:
            service.uninstall_drill(agents_dir=agents_dir, run=logged_run)
            note("drill unit uninstalled")
        except Exception as exc:  # noqa: BLE001
            note(f"uninstall ERROR {type(exc).__name__}: {exc}")
            ok = False
    for name, v in checks:
        note(f"[{'pass' if v else 'FAIL'}] {name}")
    note(f"S6 {'PASS' if ok else 'FAIL'}")
    out = root / "drill.log"
    out.write_text("\n".join(log) + "\n", encoding="utf-8")
    if log_dir is None:
        from cimcime.workqueue import state_dir

        log_dir = state_dir() / "drills"
    log_dir.mkdir(parents=True, exist_ok=True)
    dest = log_dir / f"rollback-{datetime.now(timezone.utc):%Y-%m-%d}.log"
    shutil.copyfile(out, dest)
    return ok, dest


def _wait(timeout_s: float) -> Callable[[Path, float], bool]:
    def wait(workdir: Path, since: float) -> bool:
        end = time.time() + timeout_s
        while time.time() < end:
            if first_turn_seen(workdir, since):
                return True
            time.sleep(5)
        return False

    return wait


def _process_args() -> str:
    """Command lines of running processes started with the drill's startup prompt."""
    r = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True, timeout=15)
    return "\n".join(line for line in r.stdout.splitlines() if service.DRILL_PROMPT[:20] in line and "claude" in line)
