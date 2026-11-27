"""Runs the stdio smoke against a mock node, a mismatched mock, and live localnet.

Stdlib only. Everything goes through subprocess pipes; nothing is written
outside the project. Exit 0 only if all three scenarios pass.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable
LIVE_URL = "http://127.0.0.1:8545"


def run_mock(chain_type: int) -> tuple[subprocess.Popen[bytes], str]:
    proc = subprocess.Popen[bytes](
        [PYTHON, "dev/mock_node.py", "--chain-type", str(chain_type)],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    port = proc.stdout.readline().decode().strip()
    assert port.isdigit(), f"mock node port line: {port!r}"
    return proc, port


def run_smoke(url: str, chain_type: int, expect_failure: bool) -> int:
    cmd = [
        PYTHON,
        "dev/stdio_smoke.py",
        "--url",
        url,
        "--chain-type",
        str(chain_type),
        "--network",
        "localnet",
    ]
    if expect_failure:
        cmd.append("--expect-failure")
    return subprocess.run(cmd, cwd=ROOT, timeout=120).returncode


def main() -> int:
    failures = 0

    mock, port = run_mock(2)
    rc = run_smoke(f"http://127.0.0.1:{port}", 2, expect_failure=False)
    print(f"[mock localnet] smoke rc={rc}")
    mock.kill()
    mock.wait()
    failures += rc != 0

    mock, port = run_mock(1)
    rc = run_smoke(f"http://127.0.0.1:{port}", 1, expect_failure=True)
    print(f"[mock mismatch] smoke rc={rc}")
    mock.kill()
    mock.wait()
    failures += rc != 0

    rc = run_smoke(LIVE_URL, 2, expect_failure=False)
    print(f"[live localnet] smoke rc={rc}")
    failures += rc != 0

    print("ALL PASS" if failures == 0 else f"{failures} SCENARIO(S) FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
