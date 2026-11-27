"""Node-down fail-closed proof at the process level.

The server refuses to start (preflight) when the node is unreachable: clean
exit 1, the operator message on stderr, nothing on stdout. A server that
cannot verify its node must not serve. (The mid-session variant — node dies
after startup — is in the integration layer, where it can stop the fixture
node.)
"""

from __future__ import annotations

import importlib.util
import socket
import time
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).parent.parent.parent
EXIT_DEADLINE_S = 20.0


def _load_mcp_stdio() -> Any:
    spec = importlib.util.spec_from_file_location("mcp_stdio", REPO / "dev" / "mcp_stdio.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dead_port() -> int:
    """Bind and release a port: nothing is listening on it afterwards."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port: int = int(sock.getsockname()[1])
    sock.close()
    return port


def test_dead_node_refuses_to_start() -> None:
    stdio = _load_mcp_stdio()
    proc = stdio.spawn_server(f"http://127.0.0.1:{_dead_port()}", "localnet")
    assert proc.stdout is not None and proc.stderr is not None

    deadline = time.monotonic() + EXIT_DEADLINE_S
    while time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.1)
    assert proc.poll() is not None, "the server did not exit on its own (hang)"
    assert proc.returncode == 1, proc.returncode

    stdout_lines = [line for line in stdio.LineReader(proc.stdout).drain() if line != "\x00"]
    stderr_lines = [line for line in stdio.LineReader(proc.stderr).drain() if line != "\x00"]
    assert stdout_lines == [], f"nothing may be served on stdout: {stdout_lines!r}"
    assert any("startup failed:" in line for line in stderr_lines), stderr_lines
    assert any("unreachable" in line and "Is it running?" in line for line in stderr_lines), (
        stderr_lines
    )


def test_dead_node_with_credentials_refuses_without_leaking() -> None:
    # Secrets discipline: with credentials configured, the refusal
    # message carries the URL and nothing else — never the password.
    stdio = _load_mcp_stdio()
    proc = stdio.spawn_server(
        f"http://127.0.0.1:{_dead_port()}", "localnet", "probeuser", "probe-pass-7x2m"
    )
    assert proc.stdout is not None and proc.stderr is not None

    deadline = time.monotonic() + EXIT_DEADLINE_S
    while time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.1)
    assert proc.poll() is not None, "the server did not exit on its own (hang)"
    assert proc.returncode == 1, proc.returncode

    stdout_lines = [line for line in stdio.LineReader(proc.stdout).drain() if line != "\x00"]
    stderr_lines = [line for line in stdio.LineReader(proc.stderr).drain() if line != "\x00"]
    assert stdout_lines == [], f"nothing may be served on stdout: {stdout_lines!r}"
    assert any("unreachable" in line for line in stderr_lines), stderr_lines
    assert all("probe-pass-7x2m" not in line for line in stderr_lines), stderr_lines


def test_ambient_broadcast_gate_vars_do_not_brick_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # spawn_server strips the operator's broadcast-gate vars: the dev harness
    # is not the operator's launch, so a stray ambient value (any non-"1"
    # value bricks startup at the config layer) must not change this outcome.
    stdio = _load_mcp_stdio()
    monkeypatch.setenv("PACTUS_ENABLE_BROADCAST", "0")
    monkeypatch.setenv("PACTUS_ALLOW_MAINNET_BROADCAST", "true")
    proc = stdio.spawn_server(f"http://127.0.0.1:{_dead_port()}", "localnet")
    assert proc.stdout is not None and proc.stderr is not None

    deadline = time.monotonic() + EXIT_DEADLINE_S
    while time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.1)
    assert proc.poll() is not None, "the server did not exit on its own (hang)"
    assert proc.returncode == 1, proc.returncode
    stderr_lines = [line for line in stdio.LineReader(proc.stderr).drain() if line != "\x00"]
    assert any("unreachable" in line for line in stderr_lines), stderr_lines
    assert all("BROADCAST" not in line for line in stderr_lines), stderr_lines
