#!/usr/bin/env python3

"""Run the numbered Strands examples and report which ones finished.

    python examples/agents/strands/run_all.py            # all of them
    python examples/agents/strands/run_all.py 02 11 14   # only these

Each example runs in its own process, so its workers can't mix with another example's. An
example passes when it exits cleanly and prints no error. Read the logs to judge the answers.
These runs call a real model, so they cost tokens.
"""

import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
PARALLEL = 3
TIMEOUT_SECONDS = 600
ANSWERS = "y\n" * 20  # typed into examples that ask for approval, such as 36

# print_result() reports a failed run as "ERROR: ...", and 06_streaming.py prints an "error" event.
FAILURE = re.compile(r"^(ERROR: .*|error .*)$", re.MULTILINE)


def run(script: Path, logs: Path):
    """Return (script name, failure reason or None, seconds)."""
    started = time.monotonic()
    log = logs / f"{script.stem}.log"
    reason = None
    with log.open("w") as out:
        try:
            code = subprocess.run(
                [sys.executable, script.name],
                cwd=HERE,
                input=ANSWERS,
                text=True,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=TIMEOUT_SECONDS,
            ).returncode
            if code != 0:
                reason = f"exit code {code}"
        except subprocess.TimeoutExpired:
            reason = f"no result after {TIMEOUT_SECONDS}s"
    failed = FAILURE.search(log.read_text(errors="replace"))
    if reason is None and failed:
        reason = failed.group(0)
    return script.name, reason, time.monotonic() - started


def main() -> int:
    wanted = sys.argv[1:]
    scripts = [s for s in sorted(HERE.glob("[0-9][0-9]_*.py")) if not wanted or s.name[:2] in wanted]
    if not scripts:
        print(f"No examples match {' '.join(wanted)}")
        return 2

    logs = Path(tempfile.mkdtemp(prefix="strands-examples-"))
    print(f"Running {len(scripts)} examples; logs in {logs}")
    failures = 0
    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        for name, reason, seconds in pool.map(lambda script: run(script, logs), scripts):
            failures += reason is not None
            print(f"{'FAIL' if reason else 'PASS'}  {name:<34} {seconds:6.1f}s  {reason or ''}")
    print(f"{len(scripts) - failures} of {len(scripts)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
