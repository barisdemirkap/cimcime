"""Shared helper for the hidden checks: run each criterion in its own forked process with a timeout,
so module state, hangs and crashes in one criterion cannot affect another. Prints one JSON object."""
import json
import os
import signal
import sys
import traceback


def run(criteria: dict, timeout: int = 60) -> None:
    results = {}
    for name, fn in criteria.items():
        pid = os.fork()
        if pid == 0:
            signal.alarm(timeout)
            try:
                ok = fn() is not False
            except BaseException:  # noqa: BLE001 - any failure of the work under test is a FAIL
                if os.environ.get("CHECK_DEBUG"):
                    traceback.print_exc()
                ok = False
            sys.stdout.flush()
            os._exit(0 if ok else 1)
        _, status = os.waitpid(pid, 0)
        results[name] = os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    print(json.dumps(results))
