#!/usr/bin/env python3
"""Run the test suite on several cores, with the Mac kept awake.

    python3 tools/run_tests.py                          # everything
    python3 tools/run_tests.py tests/test_pgn.py -k fen   # any pytest arguments

Needs only uv. The exit code is pytest's. A test that runs for more than a
minute is stopped and named as a crashed worker, and the rest still run. To use
one process, for example to debug, add `-n 0`; a hang then ends the whole run.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKERS = "6"           # 4 and 8 were both slower on a Mac with 6 fast and 4 slow cores
HANG_SECONDS = 60       # above Playwright's 30s wait, so its own error shows first

PYTEST = ["uv", "run", "--no-project", "--python", "3.11",
          "--with-requirements", "requirements-dev.txt", "pytest", "-q", "-n", WORKERS, "--dist", "worksteal",
          "-o", f"faulthandler_timeout={HANG_SECONDS}", "-o", "faulthandler_exit_on_timeout=true"]


def main() -> int:
    awake = ["caffeinate", "-ims"] if shutil.which("caffeinate") else []
    clock, running = time.time(), time.monotonic()
    # Its own process group, so that servers left by a stopped worker can be ended too.
    # Stop this script with Ctrl-C or SIGTERM: after a SIGKILL, the tests keep running.
    proc = subprocess.Popen(awake + PYTEST + sys.argv[1:], cwd=ROOT, start_new_session=True)

    def end_group(*_) -> None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass

    signal.signal(signal.SIGTERM, end_group)
    signal.signal(signal.SIGINT, end_group)
    code = proc.wait()
    end_group()
    # The monotonic clock stops while a Mac sleeps, and the wall clock doesn't.
    slept = (time.time() - clock) - (time.monotonic() - running)
    if slept > 2:
        print(f"The computer slept for {slept:.0f}s during this run, so a failure may be "
              "false. Plug it in, open the lid and run it again.")
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main())
