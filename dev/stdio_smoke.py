"""End-to-end stdio smoke for the MCP server.

Spawns `python -m pactus_chain_mcp` as a subprocess, speaks MCP over stdio
(initialize -> tools/list -> tools/call), and asserts stdio hygiene: every
stdout line is JSON-RPC. Usage:

  python dev/stdio_smoke.py --url http://127.0.0.1:8545 --chain-type 2
  python dev/stdio_smoke.py --url http://127.0.0.1:PORT --chain-type 2   # mock node
  python dev/stdio_smoke.py --url http://127.0.0.1:8545 --chain-type 1 --expect-failure
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from typing import Any

from mcp_stdio import TIMEOUT_S, LineReader, send, spawn_server, wait_for


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--network", default="localnet")
    parser.add_argument("--chain-type", type=int, default=2)
    parser.add_argument("--expect-failure", action="store_true")
    args = parser.parse_args()

    proc = spawn_server(args.url, args.network)
    stdout = LineReader(proc.stdout)
    stderr = LineReader(proc.stderr)
    assert proc.stderr is not None

    try:
        if args.expect_failure:
            return expect_startup_failure(stdout, stderr, proc)
        return expect_success(stdout, proc, args.chain_type, args.network)
    finally:
        proc.kill()
        proc.wait(timeout=10)


def expect_success(
    stdout: LineReader, proc: subprocess.Popen[Any], chain_type: int, network: str
) -> int:
    send(
        proc,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "stdio-smoke", "version": "0.1.0"},
            },
        },
    )
    init = wait_for(stdout, 1, TIMEOUT_S)
    server_info = init["result"]["serverInfo"]
    assert server_info["name"] == "pactus-chain", server_info

    send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = wait_for(stdout, 2, TIMEOUT_S)["result"]["tools"]
    names = [t["name"] for t in tools]
    assert "get_chain_info" in names, names
    assert "get_node_info" in names, names

    send(
        proc,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_chain_info"}},
    )
    call = wait_for(stdout, 3, TIMEOUT_S)
    result = call["result"]
    assert not result.get("isError"), result
    payload = json.loads(result["content"][0]["text"])
    assert payload["last_block_height"] > 0, payload
    assert payload["chain_type"] == chain_type, payload
    assert payload["network"] == network, payload
    # power arrives as an exact int string + a display number, no
    # bare key. The value is node state (mock: 2, live localnet: 4 bootstrap
    # validators), so assert the contract, not the state.
    power = payload["total_power_nanopac"]
    assert power == str(int(power)), payload
    assert payload["total_power_pac"] == int(power) / 1_000_000_000, payload
    assert "total_power" not in payload, payload
    print(
        f"OK: get_chain_info -> height {payload['last_block_height']}, "
        f"chain_type {chain_type}, power {payload['total_power_pac']} PAC"
    )

    send(
        proc,
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_node_info"}},
    )
    call = wait_for(stdout, 4, TIMEOUT_S)
    result = call["result"]
    assert not result.get("isError"), result
    node = json.loads(result["content"][0]["text"])
    # untrusted moniker is wrapped, time is unix + ISO side by side
    assert node["moniker"] == {"untrusted_text": str(node["moniker"]["untrusted_text"])}, node
    assert isinstance(node["started_at_iso"], str) and "T" in node["started_at_iso"], node
    print(f"OK: get_node_info -> network {node['network_name']}, moniker wrapped")
    return 0


def expect_startup_failure(
    stdout: LineReader, stderr: LineReader, proc: subprocess.Popen[Any]
) -> int:
    # Poll stderr until the process exits; the server may still be booting,
    # so a fixed drain window is too short. Scan all collected lines after
    # exit: the refusal message is written last, at shutdown.
    import time

    deadline = time.monotonic() + TIMEOUT_S
    lines: list[str] = []
    while time.monotonic() < deadline and proc.poll() is None:
        lines.extend(line for line in stderr.take_lines(0.2) if line != "\x00")
    lines.extend(line for line in stderr.drain() if line != "\x00")
    for line in lines:
        if "startup failed: Network mismatch" in line:
            print(f"OK: refused to start: {line}")
            if proc.wait(timeout=10) != 1:
                return 1
            if stdout.drain():
                return 1  # anything on stdout means it served
            return 0
    print(f"FAIL: no refusal message; stderr tail: {lines[-3:]!r}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
