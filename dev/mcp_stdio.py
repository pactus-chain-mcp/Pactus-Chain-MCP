"""Shared MCP-over-stdio plumbing for the dev harnesses (smoke, integration).

Spawns `python -m pactus_chain_mcp` and speaks the JSON-RPC line protocol on
its stdio, enforcing stdio hygiene: every stdout line must be JSON-RPC.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

TIMEOUT_S = 30.0
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class LineReader:
    def __init__(self, stream: Any) -> None:
        self._queue: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._run, args=(stream,), daemon=True).start()

    def _run(self, stream: Any) -> None:
        for line in stream:
            # Strip the full line ending: a Windows text pipe delivers CRLF, and a
            # leftover \r would ride along into every consumer.
            self._queue.put(line.decode(errors="replace").rstrip("\r\n"))
        self._queue.put(None)

    def next_line(self, timeout: float) -> str:
        try:
            item = self._queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("no line from the server") from exc
        if item is None:
            raise TimeoutError("the server closed stdout")
        return item

    def take_lines(self, timeout: float) -> list[str]:
        lines: list[str] = []
        while True:
            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                return lines
            if item is None:
                lines.append("\x00")  # stream closed
                return lines
            lines.append(item)

    def drain(self) -> list[str]:
        out: list[str] = []
        while True:
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                return out
            if item is None:
                return out
            out.append(item)


def spawn_server(
    url: str,
    network: str,
    user: str | None = None,
    password: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen[Any]:
    env = dict(os.environ)
    # Dev harnesses are not the operator's launch: a stray ambient broadcast
    # gate var would flip (or, with a bad value, brick) the spawned server.
    env.pop("PACTUS_ENABLE_BROADCAST", None)
    env.pop("PACTUS_ALLOW_MAINNET_BROADCAST", None)
    env.pop("PACTUS_BROADCAST_MAX_NANOPAC", None)
    env.pop("PACTUS_BROADCAST_DAILY_MAX_NANOPAC", None)
    env.pop("PACTUS_BROADCAST_ALLOW_ADDRESSES", None)
    # Harness broadcast attempts (e.g. the refused probe) must not write the
    # operator's audit log or state files.
    env.pop("PACTUS_BROADCAST_STATE_DIR", None)
    env["PACTUS_BROADCAST_STATE_DIR"] = tempfile.mkdtemp(prefix="pactus-dev-state-")
    # The harness loops many tools against one server in seconds: the read
    # limit stays off (production keeps its default). An ambient operator
    # value (or a typo in it) must not slow or brick the dev launch.
    env["PACTUS_READ_CALLS_PER_MINUTE"] = "0"
    env["PACTUS_JSONRPC_URL"] = url
    env["PACTUS_NETWORK"] = network
    if user is not None and password is not None:
        env["PACTUS_AUTH_USER"] = user
        env["PACTUS_AUTH_PASS"] = password
    if extra_env:
        # Applied last on purpose: it may override the harness pins above
        # (documented precedence, same as the integration fixture). Callers
        # must not use it to re-add the popped PACTUS_BROADCAST_* vars.
        env.update(extra_env)
    return subprocess.Popen(
        [sys.executable, "-m", "pactus_chain_mcp"],
        cwd=PROJECT_ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def send(proc: subprocess.Popen[Any], message: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write((json.dumps(message) + "\n").encode())
    proc.stdin.flush()


def wait_for(reader: LineReader, proc_id: int | None, timeout: float) -> dict[str, Any]:
    """Read lines until the response with this id (notifications carry no id)."""
    while True:
        line = reader.next_line(timeout)
        message: dict[str, Any] = json.loads(line)  # stdio hygiene: every line is JSON
        assert "jsonrpc" in message, f"non-JSON-RPC line on stdout: {line!r}"
        if message.get("id") == proc_id:
            return message
