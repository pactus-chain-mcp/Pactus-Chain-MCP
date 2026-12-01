"""Stdio hygiene gate: the server subprocess must emit
JSON-RPC only on stdout and its logs on stderr, in both spec eras the SDK
claims to serve: the 2025-era initialize handshake and the 2026-07-28
server/discover exchange.

The node is an in-process mock (dev/mock_node.py); the server is a real
subprocess, so this is a unit test with no Docker.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest

REPO = Path(__file__).parent.parent.parent
TIMEOUT_S = 30.0

MODERN_VERSION = "2026-07-28"
# The 2026-07-28 per-request envelope: every modern-era request carries
# params._meta with protocolVersion + clientCapabilities (mcp SDK inbound
# ladder; stdio skips the header rung).
STAMP = {
    "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
    "io.modelcontextprotocol/clientInfo": {"name": "hygiene-2026", "version": "0.1.0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
TOOL_ORDER = (
    "get_chain_info",
    "get_block",
    "get_block_hash",
    "get_block_height",
    "get_account",
    "get_validator",
    "get_validator_by_number",
    "get_public_key",
    "get_committee_info",
    "get_transaction",
    "get_mempool",
    "estimate_fee",
    "check_transaction",
    "get_node_info",
    "get_network_info",
    "list_peers",
    "verify_message",
    "decode_raw_transaction",
    "decode_address",
    "build_transfer",
    "build_bond",
    "build_unbond",
    "build_withdraw",
    "build_batch_transfer",
    "broadcast_transaction",
)


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mock_node() -> tuple[Any, int]:
    """The stdlib mock node on an ephemeral port, in a daemon thread."""
    mock = _load("mock_node", REPO / "dev" / "mock_node.py")
    server = ThreadingHTTPServer(("127.0.0.1", 0), mock.Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def _spawn(port: int) -> tuple[Any, Any, Any, Any]:
    stdio = _load("mcp_stdio", REPO / "dev" / "mcp_stdio.py")
    proc = stdio.spawn_server(f"http://127.0.0.1:{port}", "localnet")
    assert proc.stdout is not None and proc.stderr is not None
    return stdio, proc, stdio.LineReader(proc.stdout), stdio.LineReader(proc.stderr)


class Hygiene:
    """Reads stdout lines, asserting on every one: JSON, then a JSON-RPC key."""

    def __init__(self, stdio: Any, proc: Any, stdout: Any, stderr: Any) -> None:
        self._stdio = stdio
        self._proc = proc
        self._stdout = stdout
        self._stderr = stderr

    def call(self, message: dict[str, Any]) -> dict[str, Any]:
        self._stdio.send(self._proc, message)
        while True:
            line = self._stdout.next_line(TIMEOUT_S)
            parsed: Any = json.loads(line)
            assert isinstance(parsed, dict) and "jsonrpc" in parsed, (
                f"non-JSON-RPC line on stdout: {line!r}"
            )
            if parsed.get("id") == message["id"]:
                return parsed

    def notify(self, message: dict[str, Any]) -> None:
        self._stdio.send(self._proc, message)

    def stderr_lines(self) -> list[str]:
        return [line for line in self._stderr.drain() if line != "\x00"]

    def close(self) -> None:
        self._proc.kill()
        self._proc.wait(timeout=10)


def _result(message: dict[str, Any]) -> dict[str, Any]:
    assert "result" in message, message
    return cast("dict[str, Any]", message["result"])


def _assert_logs_on_stderr(h: Hygiene) -> None:
    """The server's operator log must appear on stderr (not stdout); the
    startup line names the endpoint, the network and the provenance note."""
    lines = h.stderr_lines()
    assert any(
        "serving at" in line and "(localnet) — configured endpoint" in line for line in lines
    ), lines


def test_era_2025_initialize_sequence() -> None:
    server, port = _mock_node()
    try:
        stdio, proc, stdout, stderr = _spawn(port)
        h = Hygiene(stdio, proc, stdout, stderr)
        try:
            init = h.call(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "hygiene-2025", "version": "0.1.0"},
                    },
                }
            )
            info = _result(init)
            assert info["serverInfo"]["name"] == "pactus-chain", info
            h.notify({"jsonrpc": "2.0", "method": "notifications/initialized"})

            tools = _result(h.call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
            assert [t["name"] for t in tools["tools"]] == list(TOOL_ORDER)

            chain = _result(
                h.call(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "get_chain_info", "arguments": {}},
                    }
                )
            )
            payload = json.loads(chain["content"][0]["text"])
            assert payload["last_block_height"] == 42, payload
            assert payload["chain_type"] == 2, payload
        finally:
            h.close()
        _assert_logs_on_stderr(h)
    finally:
        server.shutdown()


def test_era_2026_discover_sequence() -> None:
    server, port = _mock_node()
    try:
        stdio, proc, stdout, stderr = _spawn(port)
        h = Hygiene(stdio, proc, stdout, stderr)
        try:
            discover = h.call(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "server/discover",
                    "params": {"_meta": dict(STAMP)},
                }
            )
            # The 2026 wire is camelCase: supportedVersions + _meta.serverInfo.
            result = _result(discover)
            assert MODERN_VERSION in result["supportedVersions"], result
            assert "tools" in result["capabilities"], result
            assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "pactus-chain"

            tools = _result(
                h.call(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/list",
                        "params": {"_meta": dict(STAMP)},
                    }
                )
            )
            assert [t["name"] for t in tools["tools"]] == list(TOOL_ORDER)

            node = _result(
                h.call(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "get_node_info",
                            "arguments": {},
                            "_meta": dict(STAMP),
                        },
                    }
                )
            )
            payload = json.loads(node["content"][0]["text"])
            moniker = payload["moniker"]
            assert isinstance(moniker, dict) and "untrusted_text" in moniker, payload
        finally:
            h.close()
        _assert_logs_on_stderr(h)
    finally:
        server.shutdown()


def test_startup_line_wire_bytes_are_utf8_under_a_forced_code_page() -> None:
    """A Windows pipe encodes with the locale code page (cp1252): the
    startup line's em dash would ship as byte 0x97, invalid UTF-8 for
    every pipe reader (MCP clients, dev harnesses). The server must
    reconfigure its piped stdio to UTF-8, whatever the locale forces."""
    stdio = _load("mcp_stdio", REPO / "dev" / "mcp_stdio.py")
    server, port = _mock_node()
    try:
        proc = stdio.spawn_server(
            f"http://127.0.0.1:{port}", "localnet", extra_env={"PYTHONIOENCODING": "cp1252"}
        )
        assert proc.stderr is not None
        try:
            buf = b""
            while not (b"serving at" in buf and buf.endswith(b"\n")):
                chunk = os.read(proc.stderr.fileno(), 4096)
                if not chunk:
                    break
                buf += chunk
            assert b"serving at" in buf, f"no startup line; stderr: {buf!r}"
            line = buf.split(b"serving at", 1)[1]
            assert b"\xe2\x80\x94" in line, f"startup line is not UTF-8 on the wire: {line[:80]!r}"
        finally:
            proc.kill()
            proc.wait(timeout=10)
    finally:
        server.shutdown()


def test_line_reader_replaces_an_invalid_utf8_byte_instead_of_dying() -> None:
    """Harness side: a non-UTF-8 byte on a pipe must become U+FFFD, never
    kill the reader thread (a dead thread hangs every wait loop)."""
    stdio = _load("mcp_stdio", REPO / "dev" / "mcp_stdio.py")
    reader = stdio.LineReader(io.BytesIO(b"first \x97 byte\nsecond line\n"))
    assert reader.next_line(5.0) == "first \ufffd byte"
    assert reader.next_line(5.0) == "second line"


def test_ctrl_c_exits_quietly_with_code_130(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from pactus_chain_mcp import server as server_mod

    class _StubServer:
        def run(self, transport: str) -> None:
            raise KeyboardInterrupt

    async def _noop_preflight(config: Any) -> None:
        return None

    monkeypatch.setattr(server_mod, "preflight", _noop_preflight)
    monkeypatch.setattr(
        server_mod, "build_server", lambda config, include_tx_family=True: _StubServer()
    )
    config: Any = object()
    with pytest.raises(SystemExit) as exc:
        server_mod._run(lambda: config, include_tx_family=False)
    assert exc.value.code == 130
    captured = capsys.readouterr()
    assert "stopped by Ctrl+C" in captured.err
    assert "Traceback" not in captured.err


def test_spawn_server_extra_env_overrides_the_harness_pins() -> None:
    """Documented precedence proof: extra_env is applied last and wins over
    the harness's own pins. An overridden PACTUS_NETWORK the mock node
    cannot match makes the preflight refuse (chain_type mismatch) and the
    child exits 1. Without the override the child would preflight fine and
    serve, and the wait would time out. The refusal is one fast mock round
    trip on any platform (no dead-port or retry timing)."""
    stdio = _load("mcp_stdio", REPO / "dev" / "mcp_stdio.py")
    server, port = _mock_node()
    try:
        proc = stdio.spawn_server(
            f"http://127.0.0.1:{port}", "localnet", extra_env={"PACTUS_NETWORK": "mainnet"}
        )
        assert proc.wait(timeout=TIMEOUT_S) == 1
    finally:
        server.shutdown()
