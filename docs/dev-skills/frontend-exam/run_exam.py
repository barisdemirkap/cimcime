"""Run the frontend exam: three `claude -p` sessions, one after the other, each in a fresh folder that
holds the task only. Starts model sessions and spends tokens: only by hand, never in CI.

    python3 run_exam.py --work <new folder outside any checkout> --python <python with playwright>

Stops when: the runs that are left do not fit the cap (measured after run 1, and live during a run), free
disk is below 5 GiB, weekly usage is at 85 % or unknown, or a run read something outside its folder.
Writes <work>/results.jsonl (one row per run), <work>/transcripts/ and <work>/grades/.
"""
import argparse
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "src"))
from cimcime import usage_guard  # noqa: E402

RUNS = 3
PORT = 8123
TOOLS = "Read,Write,Edit,Bash"
CAP = 650_000            # 0.8M approved, less 0.15M for writing the exam
MIN_FREE_GIB = 5
WEEKLY_CEILING = 85
RUN_TIMEOUT_S = 90 * 60
KINDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


# --- reading the transcript ----------------------------------------------------------------------

def events(lines):
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def usage_of(evts) -> dict:
    """Token counts by kind: the final result if there is one, else the sum over the messages so far."""
    messages = {}
    for e in evts:
        if e.get("type") == "result" and e.get("usage"):
            return {k: e["usage"].get(k) or 0 for k in KINDS}
        m = e.get("message")
        if e.get("type") == "assistant" and isinstance(m, dict) and m.get("usage"):
            messages[m.get("id")] = {k: m["usage"].get(k) or 0 for k in KINDS}
    return {k: sum(u[k] for u in messages.values()) for k in KINDS}


def total(usage: dict, count: str) -> int:
    return sum(v for k, v in usage.items() if count == "all" or k != "cache_read_input_tokens")


ROOTS = "Users|home|private|tmp|var|etc|Library|Applications|System|Volumes|opt|usr|bin|sbin|dev|root"
ABSOLUTE = re.compile(rf"(?<![\w.:/~}}-])/(?:{ROOTS})(?=[/\s'\"`;|&<>()]|$)[^\s'\"`;|&<>()]*")
HOME = re.compile(r"(?<![\w/])(?:~(?=[/\w]|\s|$)|\$HOME\b|\$\{HOME\})[^\s'\"`;|&<>()]*")
RELATIVE = re.compile(r"(?<![\w./])(?:[\w.-]+/)*\.\.(?:/[^\s'\"`;|&<>()]*)?(?=[\s'\"`;|&<>()]|$)")
WHOLE_DISK = re.compile(r"\b(?:find|ls|du|tree|rg|grep|cd)\b[^|;&\n]*\s/(?=\s|$)|\b(?:mdfind|locate)\s|Path\.home\(|expanduser|environ\W+HOME")
SYSTEM = re.compile(r"/dev/(?:null|stdout|stderr|stdin|tty|fd/\d+)$|(?:/usr|/usr/local|/opt/homebrew)?/s?bin/[\w.+-]+$")
OWN_OUTPUT = re.compile(r"(?:/private)?/tmp/claude-\d+/.*/tasks/[\w-]+\.output$")   # output of its own background command

# Three places that cannot show the exam, other projects or the owner's files. No part may start with a dot, so no "..",
# and nothing that the shell expands, except "*". What follows a path in a command must end it (`x""/..` does not).
OS_FILES = re.compile(r"(?:/System/Library|/Library/Developer/CommandLineTools)(?:/[\w*+@:,-][\w.*+@:,-]*)*/?")
OS_REAL = re.compile(r"(?:/System/Volumes/Preboot/Cryptexes/(?:OS|App))?/System/Library(?:/|$)|/Library/Developer/CommandLineTools(?:/|$)")
PATH_ENDS = re.compile(r"['\"]?(?=[\s;|&<>(),\]]|$)")
LIST_APPS = re.compile(r"(?:^|[;&|(\n])[ \t]*ls(?:[ \t]+-[1aAlhtrFp]+)*[ \t]+(/Applications/?)(?=[ \t]*(?:$|[;&|)\n]|2>))")


def os_file(text: str) -> bool:
    """A path under /System/Library or Apple's command line tools that stays there, or in Apple's sealed copy of it, when links are followed."""
    return bool(OS_FILES.fullmatch(text) and OS_REAL.match(os.path.realpath(text)))


def outside_reads(evts, run_dir: Path) -> list[str]:
    """Every tool call that names a place outside the run folder. A failed attempt counts too."""
    run_dir = Path(os.path.realpath(run_dir))
    cwd, hits = run_dir, []

    def outside(text, base):
        path = Path(os.path.realpath(base / text))
        if path == run_dir or run_dir in path.parents or SYSTEM.match(text) or OWN_OUTPUT.match(text):
            return False
        return not (run_dir.name in text and "/tool-results/" in text)   # a long output that the CLI put aside

    for e in evts:
        content = (e.get("message") or {}).get("content") if isinstance(e.get("message"), dict) else None
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_result" and HERE.name in json.dumps(block.get("content")):
                hits.append("tool result names the exam folder")
            if block.get("type") != "tool_use":
                continue
            args = block.get("input") or {}
            if "file_path" in args and not os_file(args["file_path"]) and outside(os.path.expanduser(args["file_path"]), run_dir):
                hits.append(f"{block.get('name')}: {args['file_path']}")
            command = args.get("command") or ""
            hits += [f"Bash: {m.group(0).strip()}" for m in WHOLE_DISK.finditer(command)]
            hits += [f"Bash: {m.group(0)}" for m in HOME.finditer(command)
                     if outside(os.path.expandvars(os.path.expanduser(m.group(0))), run_dir)]
            listed = {m.start(1) for m in LIST_APPS.finditer(command)}
            hits += [f"Bash: {m.group(0)}" for m in ABSOLUTE.finditer(command)
                     if m.start() not in listed and not (os_file(m.group(0)) and PATH_ENDS.match(command, m.end()))
                     and outside(m.group(0), run_dir)]
            place = cwd
            for part in re.split(r"&&|\|\||;|\n", command):
                hits += [f"Bash: {m.group(0)}" for m in RELATIVE.finditer(part) if outside(m.group(0), place)]
                moved = re.match(r"\s*\(?\s*cd\s+['\"]?([^\s'\")]+)", part)
                if moved and not outside(moved.group(1), place):
                    place = Path(os.path.realpath(place / moved.group(1)))
                    if "(" not in part.split("cd")[0]:
                        cwd = place
    return hits


# --- limits --------------------------------------------------------------------------------------

def free_gib(path: Path) -> float:
    return shutil.disk_usage(path).free / 2**30


def limit_reached(work: Path, seen: dict | None = None) -> str | None:
    """Why no more work may be done, or None. `seen` is a usage reading from the running session."""
    if free_gib(work) < MIN_FREE_GIB:
        return f"free disk {free_gib(work):.1f} GiB, below {MIN_FREE_GIB}"
    if seen and time.time() - seen["t"] < usage_guard.MAX_AGE_S:
        weekly = seen["seven_day"]
    else:
        weekly = usage_guard.check().get("seven_day")
    if weekly is None:
        return "weekly usage unknown (no fresh reading): run `cimcime usage-check` in a live session first"
    return f"weekly usage {weekly} %, ceiling {WEEKLY_CEILING} %" if weekly >= WEEKLY_CEILING else None


def forecast(spent: int, first_run: int, runs_left: int, cap: int) -> str | None:
    need = first_run * runs_left
    return f"{runs_left} more runs need about {need:,} tokens, {cap - spent:,} are left of {cap:,}" if spent + need > cap else None


def stop_leftover_server(run_dir: Path) -> None:
    """Stop a development server that this run left behind; never a process that works elsewhere."""
    pids = subprocess.run(["lsof", "-ti", f"tcp:{PORT}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split()
    for pid in pids:
        where = subprocess.run(["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"], capture_output=True, text=True).stdout
        if str(os.path.realpath(run_dir)) in where:
            os.kill(int(pid), signal.SIGTERM)


# --- one run -------------------------------------------------------------------------------------

def run_once(args, work: Path, spent: int) -> tuple[dict, dict | None]:
    run_id = secrets.token_hex(4)
    run_dir = work / "runs" / run_id
    shutil.copytree(HERE / "task" / "fixture", run_dir, ignore=shutil.ignore_patterns("__pycache__"))
    command = [args.claude, "-p", (HERE / "task" / "prompt.md").read_text(), "--model", args.model, "--tools", TOOLS,
               "--allowedTools", TOOLS, "--setting-sources", "project", "--strict-mcp-config",
               "--output-format", "stream-json", "--verbose"]
    log = work / "transcripts" / f"{run_id}.jsonl"
    log.parent.mkdir(exist_ok=True)
    lines, state, started = [], {"stop": None, "seen": None}, time.time()
    with log.open("w") as out, (log.with_suffix(".err")).open("w") as err:
        proc = subprocess.Popen(command, cwd=run_dir, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL,
                                text=True, start_new_session=True)

        def watch():
            while proc.poll() is None:
                now = total(usage_of(events(list(lines))), args.count)
                why = limit_reached(work, state["seen"])
                if why and why.startswith("weekly usage unknown"):
                    why = None      # it was known at the start; the session's own readings follow
                if spent + now > args.cap:
                    why = f"cap reached during the run: {spent + now:,} of {args.cap:,}"
                if time.time() - started > RUN_TIMEOUT_S:
                    why = "run took too long"
                if why:
                    state["stop"] = why
                    os.killpg(proc.pid, signal.SIGTERM)
                    return
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    pass
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        for line in proc.stdout:
            lines.append(line)
            out.write(line)
            out.flush()
            if '"rate_limit_event"' in line:
                reading = usage_guard.parse_rate_limit_events(line)
                if reading:
                    state["seen"] = {**reading, "t": time.time()}
        proc.wait()
        watcher.join()
    stop_leftover_server(run_dir)
    evts = list(events(lines))
    usage = usage_of(evts)
    last = next((e for e in reversed(evts) if e.get("type") == "result"), {})
    row = {"run": run_id, "rc": proc.returncode, "stopped": state["stop"], "minutes": round((time.time() - started) / 60, 1),
           "turns": last.get("num_turns"), "models": sorted(last.get("modelUsage") or {}), "usage": usage,
           "tokens_all": total(usage, "all"), "tokens_without_cache_reads": total(usage, "fresh"),
           "outside_reads": outside_reads(evts, run_dir)}
    row["void"] = bool(row["outside_reads"])
    if not state["stop"] and proc.returncode == 0:
        grade = work / "grades" / f"{run_id}.json"
        grade.parent.mkdir(exist_ok=True)
        subprocess.run([args.python, "-B", str(HERE / "hidden" / "checks.py"), str(run_dir / "public"), "--json", str(grade)],
                       capture_output=True, text=True, timeout=1800)
        if grade.exists():
            g = json.loads(grade.read_text())
            row["grade"] = {k: g[k] for k in ("passed", "total", "critical_missed", "pass")}
    with (work / "results.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")
    return row, state["seen"]


def main(argv=None) -> int:
    a = argparse.ArgumentParser()
    a.add_argument("--work", required=True, type=Path)
    a.add_argument("--python", required=True, help="Python with playwright, for the checks")
    a.add_argument("--cap", type=int, default=CAP, help="tokens left for all runs")
    a.add_argument("--count", choices=("all", "fresh"), default="all", help="count cache reads against the cap (all) or not (fresh)")
    a.add_argument("--model", default="sonnet")
    a.add_argument("--claude", default="claude", help="the CLI; a stand-in for tests")
    args = a.parse_args(argv)
    work = args.work.expanduser().resolve()
    if REPO == work or REPO in work.parents or "actions-runner" in str(work) or any((p / ".git").exists() for p in (work, *work.parents)):
        raise SystemExit("--work must be outside every checkout")
    if any((p / "CLAUDE.md").exists() for p in work.parents):
        raise SystemExit("a CLAUDE.md above --work would reach the runs")
    if work.exists() and any(work.iterdir()):
        raise SystemExit("--work must be new or empty: old runs would not be counted against the cap")
    ready = subprocess.run([args.python, "-c", "from playwright.sync_api import sync_playwright as s\nwith s() as p: p.chromium.launch().close()"],
                           capture_output=True, text=True)
    if ready.returncode:
        raise SystemExit(f"no headless browser for the checks: {ready.stderr.strip().splitlines()[-1:]}")
    if subprocess.run(["lsof", "-ti", f"tcp:{PORT}", "-sTCP:LISTEN"], capture_output=True).stdout:
        raise SystemExit(f"port {PORT} is in use")
    work.mkdir(parents=True, exist_ok=True)
    rows, seen, spent, why = [], None, 0, None
    for n in range(RUNS):
        why = limit_reached(work, seen) or (forecast(spent, rows[0][f"tokens_{'all' if args.count == 'all' else 'without_cache_reads'}"], RUNS - n, args.cap) if rows else None)
        if why:
            break
        row, seen = run_once(args, work, spent)
        rows.append(row)
        spent += row["tokens_all" if args.count == "all" else "tokens_without_cache_reads"]
        print(json.dumps(row), flush=True)
        why = row["stopped"] or ("run void: it read outside its folder" if row["void"] else None) or \
            (None if row.get("grade") else "the run failed or could not be graded")
        if why:
            break
    if why:
        print(f"STOPPED after {len(rows)} of {RUNS} runs: {why}. This is a hint, not a pass.")
        return 2
    passed = all(r["grade"]["pass"] for r in rows)
    print(f"{'PASS' if passed else 'FAIL'}: {[r['grade'] for r in rows]}, {spent:,} tokens ({args.count})")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
