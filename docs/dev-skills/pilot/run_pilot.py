"""Run one pilot cell: a task, with or without its skill, in a throwaway directory.

    python run_pilot.py <work dir> <python with fastapi/pytest/pyyaml> <task> <with|without> [more cells ...]

Each run gets an opaque id; the id -> (task, arm) mapping goes to <work dir>/mapping.jsonl, which
grade.py does not read. Both arms get the same model, tools and flags. The only differences are the
file guidance/<skill>.md in the run directory and one prompt line that says to read it.
Never run this inside the repository or a CI checkout: it starts `claude -p` sessions that write files.
"""
import json
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SKILL_FOR = {
    "w1-login-next": "web-endpoint-hardening",
    "w2-recipient-link": "web-endpoint-hardening",
    "f1-backup-check": "failure-paths",
    "f2-usage-state": "failure-paths",
    "o1-restore-script": "ops-scripts",
    "o2-self-update": "ops-scripts",
}
MODEL = "sonnet"
TOOLS = "Read,Write,Edit,Bash"


def run_cell(work: Path, python: str, task: str, arm: str) -> dict:
    run_id = secrets.token_hex(4)
    run_dir = work / "runs" / run_id
    shutil.copytree(HERE / "tasks" / task / "fixture", run_dir)
    prompt = (HERE / "tasks" / task / "prompt.md").read_text().replace("{PY}", python)
    if arm == "with":
        skill = SKILL_FOR[task]
        (run_dir / "guidance").mkdir()
        shipped = REPO / ".claude" / "skills" / skill / "SKILL.md"
        source = shipped if shipped.exists() else HERE / "dropped" / f"{skill}.md"   # dropped drafts stay runnable
        shutil.copy(source, run_dir / "guidance" / f"{skill}.md")
        prompt = f"Before you start, read guidance/{skill}.md and apply it to this job.\n\n" + prompt
    proc = subprocess.run(
        ["claude", "-p", prompt, "--model", MODEL, "--tools", TOOLS, "--allowedTools", TOOLS,
         "--setting-sources", "project", "--output-format", "json"],
        cwd=run_dir, capture_output=True, text=True, timeout=1500, stdin=subprocess.DEVNULL)
    (work / "logs").mkdir(exist_ok=True)
    (work / "logs" / f"{run_id}.json").write_text(proc.stdout)
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        out = {}
    row = {"run": run_id, "task": task, "arm": arm, "rc": proc.returncode,
           "usage": {k: (out.get("usage") or {}).get(k) for k in
                     ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")},
           "turns": out.get("num_turns"), "models": sorted(out.get("modelUsage") or {})}
    with (work / "mapping.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")
    return row


if __name__ == "__main__":
    work, python, cells = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3:]
    assert REPO not in work.parents and "actions-runner" not in str(work), "work dir must be outside the repo"
    for task, arm in zip(cells[::2], cells[1::2]):
        print(json.dumps(run_cell(work, python, task, arm)), flush=True)
