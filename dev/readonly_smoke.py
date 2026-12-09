"""Drive the read-only entry point over stdio with ZERO PACTUS_* env.

Reads only against the endpoint the zero-config default picks (public
mainnet, reads only): the initialize handshake, tools/list (exactly the
19 reading tools plus get_address_history, on by default), get_node_info
(the provenance fields), get_chain_info (a live height), and the startup
line on stderr.

Usage:
    python dev/readonly_smoke.py <server command> [args...]
e.g.
    python dev/readonly_smoke.py ~/.local/bin/pactus-chain-mcp-readonly
    python dev/readonly_smoke.py uv run --directory local/bundle-stage pactus-chain-mcp-readonly
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import mcp_stdio

TIMEOUT_S = 60.0  # preflight makes one real network call to the public mainnet

# The read-only entry's registry with zero env: the 19 reading tools plus the
# address history (on by default on mainnet), in order (kept in sync with
# tests/unit/test_server.py READONLY_TOOL_ORDER).
READONLY_TOOLS = (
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
    "get_address_history",
)

DEFAULT_URL = "https://bootstrap1.pactus.org/jsonrpc"
STARTUP_LINE = f"serving at {DEFAULT_URL} (mainnet) — public community RPC: sees every query"


def _zero_env() -> dict[str, str]:
    """The harness's launch env: no PACTUS_* at all (the zero-config proof)."""
    return {k: v for k, v in os.environ.items() if not k.startswith("PACTUS_")}


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    proc = subprocess.Popen(
        argv,
        env=_zero_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None and proc.stderr is not None
    stdout = mcp_stdio.LineReader(proc.stdout)
    stderr = mcp_stdio.LineReader(proc.stderr)
    try:
        # preflight runs before the transport serves: wait for the startup
        # line on stderr (a refusal exits the process instead).
        started = False
        startup_line = ""
        for _ in range(200):
            for line in stderr.take_lines(0.5):
                if line == "\x00":
                    break
                if STARTUP_LINE in line:
                    started = True
                    startup_line = line
            if started:
                break
        if not started:
            tail = "\n".join(stderr.take_lines(1.0))
            print(f"server did not start; stderr tail:\n{tail}", file=sys.stderr)
            return 1

        mcp_stdio.send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "readonly-smoke", "version": "0.1.0"},
                },
            },
        )
        init = mcp_stdio.wait_for(stdout, 1, TIMEOUT_S)
        result = init["result"]
        assert result["serverInfo"]["name"] == "pactus-chain", result
        instructions = result.get("instructions", "")
        assert "the configured network, confirmed at startup" in instructions, (
            "the assistant instructions are missing"
        )
        assert f"the mainnet network at {DEFAULT_URL}" in instructions, (
            "the instructions do not name the configured network and endpoint"
        )
        mcp_stdio.send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        mcp_stdio.send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = mcp_stdio.wait_for(stdout, 2, TIMEOUT_S)["result"]["tools"]
        names = [t["name"] for t in tools]
        assert names == list(READONLY_TOOLS), (
            f"tool list is not the 20 zero-env reading tools in order:\n{names}"
        )

        mcp_stdio.send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_node_info"},
            },
        )
        node = json.loads(mcp_stdio.wait_for(stdout, 3, TIMEOUT_S)["result"]["content"][0]["text"])
        assert node["network"] == "mainnet", node
        assert node["node_url"] == DEFAULT_URL, node
        assert node["provenance"] == "public community RPC", node
        assert isinstance(node["moniker"], dict) and "untrusted_text" in node["moniker"], node

        mcp_stdio.send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_chain_info"},
            },
        )
        chain = json.loads(mcp_stdio.wait_for(stdout, 4, TIMEOUT_S)["result"]["content"][0]["text"])
        assert isinstance(chain["last_block_height"], int) and chain["last_block_height"] > 0, chain
        assert chain["network"] == "mainnet", chain
        print(f"SMOKE PASS: startup line: {startup_line}")
        print(f"SMOKE PASS: {len(names)} tools (19 reading + address history, no send tools)")
        print(
            f"SMOKE PASS: zero env -> network {node['network']!r} at {node['node_url']} "
            f"(provenance {node['provenance']!r})"
        )
        print(f"SMOKE PASS: get_chain_info last_block_height {chain['last_block_height']}")
        return 0
    finally:
        proc.kill()
        proc.wait(timeout=10)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
