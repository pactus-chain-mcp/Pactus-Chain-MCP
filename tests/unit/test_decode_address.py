"""decode_address: a local decoder (no node call) for any network's address."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent

from pactus_chain_mcp.config import Config
from pactus_chain_mcp.server import build_server
from pactus_chain_mcp.validation import bech32m_encode, describe_address

TESTNET_VALIDATOR = "tpc1plz9mhdvxyfv8agf5dj43re9m3meyee5q52wzmv"  # type 1 (recorded node answer)
TESTNET_BLS = "tpc1z2z6q7ylz9xkavmwrkw904pr0vvprwg5y9kzqw0"  # type 2 (recorded node answer)
TESTNET_ED25519 = "tpc1rdgtxqzddp58vy9486wnmltq74z7vrd4583le4q"  # type 3 (recorded node answer)
MAINNET_BLS = "pc1zmy564huaxd4cmzgyujqe55dr3pgsg336pp4m3l"  # live mainnet address
MAINNET_VALIDATOR = "pc1ps5m25sswzagt04swvz6ukhl3g8j6d26hvq2pht"  # live mainnet address


def _to_five(data: bytes) -> list[int]:
    acc, bits, out = 0, 0, []
    for byte in data:
        acc = (acc << 8) | byte
        bits += 8
        while bits >= 5:
            bits -= 5
            out.append((acc >> bits) & 31)
    if bits:
        out.append((acc << (5 - bits)) & 31)
    return out


def _address(hrp: str, type_byte: int, payload: bytes = bytes(range(20))) -> str:
    return bech32m_encode(hrp, [type_byte, *_to_five(payload)])


SECP256K1 = _address("pc", 4)


@pytest.mark.parametrize(
    ("addr", "network", "kind", "type_name", "type_number"),
    [
        (TESTNET_VALIDATOR, "testnet or localnet", "validator", "validator", 1),
        (TESTNET_BLS, "testnet or localnet", "account", "bls", 2),
        (TESTNET_ED25519, "testnet or localnet", "account", "ed25519", 3),
        (SECP256K1, "mainnet", "account", "secp256k1", 4),
        (MAINNET_BLS, "mainnet", "account", "bls", 2),
        (MAINNET_VALIDATOR, "mainnet", "validator", "validator", 1),
    ],
)
def test_describe_each_type(
    addr: str, network: str, kind: str, type_name: str, type_number: int
) -> None:
    out = describe_address(addr)
    assert out["address"] == addr
    assert out["address_network"] == network
    assert out["kind"] == kind
    assert out["type"] == type_name
    assert out["type_number"] == type_number
    hash_hex = out["hash_hex"]
    assert isinstance(hash_hex, str) and len(hash_hex) == 40
    assert out["valid"] is True


def test_describe_payload_bytes() -> None:
    assert describe_address(SECP256K1)["hash_hex"] == bytes(range(20)).hex()


def test_describe_treasury() -> None:
    out = describe_address("0" * 42)
    assert out["type"] == "treasury"
    assert out["kind"] == "account"
    assert out["address_network"] == "any"


def test_describe_uppercase_is_returned_lowercase() -> None:
    assert describe_address(MAINNET_BLS.upper())["address"] == MAINNET_BLS


@pytest.mark.parametrize(
    ("addr", "message"),
    [
        (MAINNET_BLS[:-1] + ("q" if MAINNET_BLS[-1] != "q" else "p"), "checksum"),
        (_address("xyz", 2), "Unknown address prefix"),
        (_address("public", 2), "Unknown address prefix"),
        (_address("pc", 5), "Unknown address type: 5"),
        (_address("pc", 2, bytes(19)), "length"),
        ("", "checksum"),
        ("0" * 41, "checksum"),
    ],
)
def test_describe_refuses_bad_addresses(addr: str, message: str) -> None:
    with pytest.raises(ToolError, match=message):
        describe_address(addr)


@pytest.mark.parametrize("bad", [42, None, ["pc1"]])
def test_describe_refuses_non_strings(bad: Any) -> None:
    with pytest.raises(ToolError, match="expected a string"):
        describe_address(bad)


class _NoNode:
    calls = 0

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def post(
        self, method: str, params: dict[str, Any] | None = None, *, retry: bool = True
    ) -> dict[str, Any]:
        _NoNode.calls += 1
        return {}


def _tool(network: str, address: str) -> dict[str, Any]:
    config = Config("http://127.0.0.1:9999", network, None, None, 15.0, 1024)
    server = build_server(config, client_factory=lambda c: _NoNode(), include_tx_family=False)

    async def run() -> dict[str, Any]:
        lifespan = server.settings.lifespan
        assert lifespan is not None
        async with lifespan(server):
            result = await server.call_tool("decode_address", {"address": address})
            assert isinstance(result, CallToolResult)
            block = result.content[0]
            assert isinstance(block, TextContent)
            parsed: dict[str, Any] = json.loads(block.text)
            return parsed

    return asyncio.run(run())


def test_tool_decodes_another_networks_address_without_a_node_call() -> None:
    _NoNode.calls = 0
    out = _tool("mainnet", TESTNET_BLS)
    assert out["type"] == "bls"
    assert out["address_network"] == "testnet or localnet"
    assert out["matches_configured_network"] is False
    assert out["network"] == "mainnet"  # the configured network, as in every tool
    assert _NoNode.calls == 0


def test_tool_says_when_the_address_matches_the_configured_network() -> None:
    assert _tool("mainnet", MAINNET_BLS)["matches_configured_network"] is True
    assert _tool("localnet", TESTNET_BLS)["matches_configured_network"] is True
    assert _tool("testnet", "0" * 42)["matches_configured_network"] is True
