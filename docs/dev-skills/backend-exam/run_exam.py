"""Run the backend exam. Starts model sessions and spends tokens: only by hand, never in CI.

    python3 run_exam.py --work <new folder outside any checkout> --python <python with fastapi, uvicorn, httpx>

The run uses the same Python, by its absolute path, and may read its folder. So that folder must not be in
a checkout, and its name must not give the exam away. What the runner guards, and when it stops:
`../exam_runner.py`, which all exams share.
"""
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import exam_runner as runner  # noqa: E402

LOOK = "import sys, fastapi, uvicorn, httpx; print(sys.prefix); print(sys.base_prefix)"


def folders(python):
    """The environment and the Python that it is made from: the run may read both."""
    r = subprocess.run([python, "-c", LOOK], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"{python} cannot be used: {r.stderr.strip().splitlines()[-1:]}")
    return [Path(line) for line in r.stdout.splitlines()]


def ready(python):
    if not os.path.isabs(python):
        raise SystemExit("--python must be an absolute path: the run gets it as it is")
    for folder in folders(python):
        real = Path(os.path.realpath(folder))
        if "exam" in str(folder).lower() or any((p / ".git").exists() for p in (real, *real.parents)):
            raise SystemExit(f"{folder}: the run may read this folder, so it must be outside every checkout and not name the exam")


EXAM = runner.Exam(here=HERE, cap=700_000, count="fresh", python_help="absolute path of a Python with fastapi, uvicorn and httpx, for the run and the checks",
                   ready=ready, prompt=lambda text, python: text.replace("{python}", python), allowed=folders, grade_timeout_s=3600)


def main(argv=None):
    return runner.main(EXAM, argv)


if __name__ == "__main__":
    sys.exit(main())
