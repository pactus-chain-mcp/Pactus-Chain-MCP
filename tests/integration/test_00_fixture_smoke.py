"""Fixture smoke: the throwaway node is up, gated,
seeded, and the server session speaks to it. Done-when: this passes locally
with the fixture budget < 3 min.
"""

from __future__ import annotations

import pytest
from conftest import NodeSet, StdioSession

pytestmark = pytest.mark.integration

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
    # builders + guarded broadcast: keep in sync with
    # tests/unit/test_stdio_hygiene.py TOOL_ORDER and the test_server registry pin
    "build_transfer",
    "build_bond",
    "build_unbond",
    "build_withdraw",
    "build_batch_transfer",
    "broadcast_transaction",
)


def test_registry_order(server: StdioSession) -> None:
    assert server.tools() == list(TOOL_ORDER)


def test_node_info(server: StdioSession) -> None:
    payload = server.call("get_node_info")
    # network_name is the genesis chain parameter ("pactus-localnet"); it is
    # marked untrusted node text, like the node's moniker.
    assert payload["network_name"] == {"untrusted_text": "pactus-localnet"}, payload
    moniker = payload["moniker"]
    assert isinstance(moniker, dict) and "untrusted_text" in moniker, payload
    assert isinstance(payload["started_at_iso"], str) and "T" in payload["started_at_iso"]
    # Server-generated provenance: the configured own node, not a public RPC.
    assert payload["node_url"] == server.url, payload
    assert payload["network"] == "localnet", payload
    assert payload["provenance"] == "configured endpoint", payload


def test_fixture_precondition(nodes: NodeSet) -> None:
    # The fixture proves its own precondition: on an owned node the seed
    # succeeded (txid + signed raw hex captured, both 64-hex).
    if nodes.main.owned:
        seed = nodes.seeded
        assert seed is not None, "fixture-owned main node must be seeded"
        assert len(seed.txid) == 64 and all(c in "0123456789abcdef" for c in seed.txid)
        assert len(seed.raw_hex) >= 64 and int(seed.raw_hex, 16) >= 0
        assert seed.memo
    else:
        assert nodes.seeded is None
