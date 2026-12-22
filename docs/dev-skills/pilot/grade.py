"""Grade every run directory with its task's hidden check, without knowing the arm.

    python grade.py <work dir> <python with fastapi/pytest/pyyaml>     -> <work dir>/grades.jsonl
    python grade.py <work dir> --tabulate                              -> markdown table on stdout

Grading reads only the run directory and a `task` marker derived from the fixture's file names; the
arm is joined from mapping.jsonl only by --tabulate, after all grades are written. The guidance/
directory of a with-skill run is moved out of the way before the check runs.
"""
import json
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent

def task_of(run_dir: Path) -> str:
    if (run_dir / "usage_state.py").exists():
        return "f2-usage-state"
    if (run_dir / "backups.py").exists():
        return "f1-backup-check"
    if (run_dir / "deploy").is_dir():
        return "o2-self-update"
    if (run_dir / "app.py").exists():
        return "w2-recipient-link" if "RECIPIENTS" in (run_dir / "app.py").read_text() else "w1-login-next"
    return "o1-restore-script"


def grade(work: Path, python: str) -> None:
    out = []
    for run_dir in sorted((work / "runs").iterdir()):
        if (run_dir / "guidance").exists():
            shutil.move(run_dir / "guidance", work / "logs" / f"{run_dir.name}-guidance")
        task = task_of(run_dir)
        proc = subprocess.run([python, str(HERE / "tasks" / task / "check.py"), str(run_dir)],
                              capture_output=True, text=True, timeout=900)
        last = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "{}"
        out.append({"run": run_dir.name, "task": task, "criteria": json.loads(last)})
    (work / "grades.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out))


def tabulate(work: Path) -> None:
    arms = {json.loads(line)["run"]: json.loads(line) for line in (work / "mapping.jsonl").read_text().splitlines()}
    cells = defaultdict(lambda: defaultdict(list))
    for line in (work / "grades.jsonl").read_text().splitlines():
        g = json.loads(line)
        for name, ok in g["criteria"].items():
            cells[name][arms[g["run"]]["arm"]].append(bool(ok))
    print("| criterion | without (pass/runs) | with (pass/runs) |\n|---|---|---|")
    totals = defaultdict(lambda: [0, 0])
    for name in sorted(cells):
        row = []
        for arm in ("without", "with"):
            runs = cells[name][arm]
            totals[(name.split(".")[0], arm)][0] += sum(runs)
            totals[(name.split(".")[0], arm)][1] += len(runs)
            row.append(f"{sum(runs)}/{len(runs)}")
        print(f"| {name} | {row[0]} | {row[1]} |")
    print("\n| task | without | with |\n|---|---|---|")
    for task in sorted({t for t, _ in totals}):
        print(f"| {task} | {totals[(task, 'without')][0]}/{totals[(task, 'without')][1]} "
              f"| {totals[(task, 'with')][0]}/{totals[(task, 'with')][1]} |")


if __name__ == "__main__":
    work = Path(sys.argv[1]).resolve()
    tabulate(work) if sys.argv[2] == "--tabulate" else grade(work, sys.argv[2])
