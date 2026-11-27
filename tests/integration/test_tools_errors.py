"""Real-node error paths: unknown heights, unknown ids,
absent accounts/validators/keys, and client-side refusals — each asserted
against the live throwaway node, not a mock. Input-format variants are the
unit layer's job; here the node is in the loop.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from conftest import Seed, StdioSession, _OwnedNode, wait_committed

from pactus_chain_mcp.validation import bech32m_decode, bech32m_encode

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).parent.parent.parent / "dev" / "fixtures"

ADDR = "tpc1rdgtxqzddp58vy9486wnmltq74z7vrd4583le4q"  # valid tpc1 (recorded node answer)
MIXED_CASE = ADDR[:-1] + ("Q" if ADDR[-1] != "Q" else "q")
BAD_CHARSET = ADDR.replace("r", "b", 1)  # 'b' is not in the bech32 charset
_decoded = bech32m_decode(ADDR)
assert _decoded is not None  # ADDR is the recorded address constant; unit tests prove it
MAINNET_HRP = bech32m_encode("pc", _decoded[1])  # valid pc1, wrong network here

ADDRESS_TOOLS = ("get_account", "get_public_key", "get_validator")
BAD_ADDRESS_VARIANTS = [
    ("too short", "tpc1"),
    ("mixed case", MIXED_CASE),
    ("bad charset", BAD_CHARSET),
    ("truncated", ADDR[:-20]),
    ("wrong HRP", MAINNET_HRP),
]


def fixture(name: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((FIXTURES / name).read_text()))


@pytest.mark.parametrize("tool", ADDRESS_TOOLS)
@pytest.mark.parametrize("label,bad", BAD_ADDRESS_VARIANTS)
def test_address_variants_refused_client_side(
    server: StdioSession, tool: str, label: str, bad: str
) -> None:
    # Every format variant that validation accepts is re-asserted through
    # EVERY address tool's boundary: every one is refused client-side,
    # none of it reaches the node.
    err = server.call_error(tool, {"address": bad})
    if label == "wrong HRP":
        assert "Wrong network prefix" in err, err
    else:
        assert "Invalid address" in err, err


@pytest.mark.parametrize("tool", ADDRESS_TOOLS)
def test_non_string_address_refused(server: StdioSession, tool: str) -> None:
    # A non-string must be refused (SDK schema or our validator — either way
    # an error result, never a node call with an int).
    err = server.call_error(tool, {"address": 123})
    assert err.strip() != "", err


def test_address_injection_payload(server: StdioSession) -> None:
    # JSON-RPC method string with quotes: user data is a typed param only —
    # the payload is treated as an opaque (invalid) string, never spliced.
    err = server.call_error("get_account", {"address": 'tpc1x", "injected": true'})
    assert "Invalid address" in err, err
    # The server is still healthy afterwards (no state poisoned).
    assert server.call("get_chain_info")["last_block_height"] > 0


def test_get_block_above_chain(server: StdioSession) -> None:
    last = server.call("get_chain_info")["last_block_height"]
    err = server.call_error("get_block", {"height": last + 10_000})
    assert "above the current chain height" in err, err


@pytest.mark.parametrize("tool", ["get_block", "get_block_hash"])
def test_height_far_above_chain(server: StdioSession, tool: str) -> None:
    # Height 10^9 — refused by the fail-fast range check
    # (against the cached chain info) before the block lookup runs.
    err = server.call_error(tool, {"height": 10**9})
    assert "above the current chain height" in err, err


def test_get_block_height_zero(server: StdioSession) -> None:
    err = server.call_error("get_block", {"height": 0})
    assert "Invalid height" in err, err


def test_get_block_hash_above_chain(server: StdioSession) -> None:
    last = server.call("get_chain_info")["last_block_height"]
    err = server.call_error("get_block_hash", {"height": last + 10_000})
    assert "above the current chain height" in err, err


def test_get_block_bad_hash(server: StdioSession) -> None:
    err = server.call_error("get_block_height", {"hash": "0" * 63})
    assert "Invalid block hash" in err, err


def test_get_account_absent(server: StdioSession) -> None:
    # Fixture 26: a valid tpc1 address with no on-chain account (NotFound).
    address = fixture("26-get_account-absent.json")["request"]["params"]["address"]
    err = server.call_error("get_account", {"address": address})
    assert "Node error: not found" in err, err


def test_get_validator_absent(server: StdioSession) -> None:
    address = fixture("22-get_validator.json")["request"]["params"]["address"]
    err = server.call_error("get_validator", {"address": address})
    assert "Node error: not found" in err, err


def test_get_validator_by_number_unknown(server: StdioSession) -> None:
    err = server.call_error("get_validator_by_number", {"number": 999})
    assert "Node error: not found" in err, err


def test_get_public_key_absent(server: StdioSession) -> None:
    address = fixture("26-get_account-absent.json")["request"]["params"]["address"]
    err = server.call_error("get_public_key", {"address": address})
    assert "Node error: not found" in err, err


def test_get_transaction_invalid_id(server: StdioSession) -> None:
    # 32 hex chars: well-formed characters, wrong length → client refusal.
    err = server.call_error("get_transaction", {"id": "ab" * 16})
    assert "Invalid transaction id" in err, err


def test_get_transaction_unknown_id(server: StdioSession) -> None:
    # The node answers an unknown id with "transaction not found" — the not
    # found category, not a client format refusal.
    err = server.call_error("get_transaction", {"id": "cd" * 32})
    assert "Node error: not found" in err, err


def test_get_transaction_tampered_id(server: StdioSession, seed: Seed, node: _OwnedNode) -> None:
    # The REAL txid, one lowercase-hex char flipped: our validator passes it,
    # so the NODE must answer not-found. The committed unflipped control first
    # proves the chain saw the id (this cannot pass while the seed is unmined).
    wait_committed(node.url, seed.txid)
    found = server.call("get_transaction", {"id": seed.txid, "verbosity": 1})
    assert found["id"] == seed.txid
    last = seed.txid[-1]
    flipped = seed.txid[:-1] + ("0" if last != "0" else "1")
    err = server.call_error("get_transaction", {"id": flipped})
    assert "Node error: not found" in err, err
    assert "Invalid transaction id" not in err, err


def test_check_transaction_bad_hex(server: StdioSession) -> None:
    err = server.call_error("check_transaction", {"raw_transaction": "abc"})  # odd length
    assert "Invalid raw transaction hex" in err, err


def test_check_transaction_oversized(server: StdioSession) -> None:
    # 1 MB of valid hex: refused client-side, never sent to the node.
    err = server.call_error("check_transaction", {"raw_transaction": "00" * 524_288})
    assert "Invalid raw transaction hex" in err, err


def test_decode_raw_transaction_bad_hex(server: StdioSession) -> None:
    err = server.call_error("decode_raw_transaction", {"raw_transaction": "zz00"})
    assert "Invalid raw transaction hex" in err, err


def test_decode_raw_transaction_oversized(server: StdioSession) -> None:
    # 1 MB of valid hex — refused client-side by the shared
    # raw-hex cap, never sent to the node (same contract as check).
    err = server.call_error("decode_raw_transaction", {"raw_transaction": "00" * 524_288})
    assert "Invalid raw transaction hex" in err, err


def test_check_transaction_non_hex(server: StdioSession) -> None:
    err = server.call_error("check_transaction", {"raw_transaction": "zz" * 8})
    assert "Invalid raw transaction hex" in err, err


def test_estimate_fee_negative(server: StdioSession) -> None:
    err = server.call_error("estimate_fee", {"amount": -1, "payload_type": 1})
    assert "Invalid amount" in err, err


def test_get_mempool_bad_payload_type(server: StdioSession) -> None:
    err = server.call_error("get_mempool", {"payload_type": 99})
    assert "Invalid payload_type" in err, err


def test_verify_message_bad_signature(server: StdioSession) -> None:
    # Fixture 41: a well-formed triple the node says is invalid — a result,
    # not an error (the model must be able to distinguish the two).
    p = server.call("verify_message", fixture("41-verify_message-badsig.json")["request"]["params"])
    assert p["is_valid"] is False


def test_verify_message_bad_input(server: StdioSession) -> None:
    # Fixture 42: signature "zz" (non-hex) → refused client-side, never
    # reaches the node (the probe recorded the node's own rejection too).
    err = server.call_error(
        "verify_message", fixture("42-verify_message-badin.json")["request"]["params"]
    )
    assert "Invalid signature" in err, err
