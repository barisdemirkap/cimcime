"""Run the frontend exam. Starts model sessions and spends tokens: only by hand, never in CI.

    python3 run_exam.py --work <new folder outside any checkout> --python <python with playwright>

What it guards, and when it stops: `../exam_runner.py`, which all exams share.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import exam_runner as runner  # noqa: E402

PORT = 8123


def ready(python):
    browser = subprocess.run([python, "-c", "from playwright.sync_api import sync_playwright as s\nwith s() as p: p.chromium.launch().close()"],
                             capture_output=True, text=True)
    if browser.returncode:
        raise SystemExit(f"no headless browser for the checks: {browser.stderr.strip().splitlines()[-1:]}")
    if subprocess.run(["lsof", "-ti", f"tcp:{PORT}", "-sTCP:LISTEN"], capture_output=True).stdout:
        raise SystemExit(f"port {PORT} is in use")


EXAM = runner.Exam(here=HERE, cap=650_000, count="all", python_help="Python with playwright, for the checks", ready=ready,
                   graded="public")       # cap: 0.8M approved, less 0.15M for writing the exam


def main(argv=None):
    return runner.main(EXAM, argv)


if __name__ == "__main__":
    sys.exit(main())
