"""Unified test runner for all automated unit tests in `tests/`.

Usage:
    uv run python -m tests.run_all
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent


def main() -> int:
    test_files = sorted(TESTS_DIR.glob("test_*.py"))
    if not test_files:
        print("No test_*.py files found in tests/.")
        return 1

    env = dict(**__import__("os").environ)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{REPO_ROOT}:{existing_pp}" if existing_pp else str(REPO_ROOT)
    env.setdefault("BRAIN_EMBED_BACKEND", "hash")

    failed: list[str] = []
    for tf in test_files:
        rel = tf.relative_to(REPO_ROOT)
        print(f"==> Running {rel}...")
        res = subprocess.run([sys.executable, str(tf)], cwd=str(REPO_ROOT), env=env, check=False)
        if res.returncode != 0:
            failed.append(str(rel))

    print()
    if failed:
        print(f"FAILED ({len(failed)}/{len(test_files)}): {', '.join(failed)}")
        return 1

    print(f"ALL {len(test_files)} TEST SUITES PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
