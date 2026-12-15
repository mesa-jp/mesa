"""Run all unittest modules sequentially in isolated subprocesses.

Running CustomTkinter GUI tests via `unittest discover` in a single Windows
process can fail during teardown due to Tcl/Tk handle interference across
modules. Executing each `tests/test_*.py` module in its own subprocess keeps
the full test suite deterministic both locally and in GitHub Actions.
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import time


_RAN_RE = re.compile(r"Ran (\d+) tests? in ")


def main() -> int:
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    tests_dir = repo_root / "tests"
    modules = sorted(tests_dir.glob("test_*.py"))
    if not modules:
        print("ERROR: No test_*.py modules found under tests/", file=sys.stderr)
        return 1

    print(f"Running {len(modules)} test modules sequentially from {repo_root}...")
    total_tests = 0
    failures: list[tuple[str, int]] = []
    t_start = time.monotonic()

    for path in modules:
        mod = f"tests.{path.stem}"
        m_start = time.monotonic()
        res = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", mod],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        dt = time.monotonic() - m_start
        combined = f"{res.stdout}\n{res.stderr}"
        m = _RAN_RE.search(combined)
        count = int(m.group(1)) if m else 0
        total_tests += count

        if res.returncode == 0:
            print(f"  [PASS] {mod} ({count} tests, {dt:.1f}s)")
        else:
            print(f"  [FAIL] {mod} (rc={res.returncode}, {dt:.1f}s)", file=sys.stderr)
            if res.stdout.strip():
                print(res.stdout, file=sys.stderr)
            if res.stderr.strip():
                print(res.stderr, file=sys.stderr)
            failures.append((mod, res.returncode))

    elapsed = time.monotonic() - t_start
    print("-" * 60)
    print(
        f"Summary: {len(modules) - len(failures)}/{len(modules)} modules passed, "
        f"{total_tests} tests executed in {elapsed:.1f}s"
    )
    if failures:
        print(f"Failed modules: {', '.join(m for m, _ in failures)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
