"""24-tool integration layer: every tool's happy path
against the seeded throwaway localnet node. The real txs are the fixture's
wallet transfers (the seed and the pool tx), not fixture copies.

Each test asserts the shaping contract on the live answer: amount pairs as
exact strings, untrusted wraps, honest caps, the 64 KiB byte cap (enforced
in StdioSession.call).
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from conftest import (
    REPO,
    SEED_MEMO,
    TREASURY,
    Seed,
    StdioSession,
    _OwnedNode,
    send_pool_tx,
    wait_committed,
)

pytestmark = pytest.mark.integration

FIXTURES = REPO / "dev" / "fixtures"


def fixture(name: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((FIXTURES / name).read_text()))


def test_get_chain_info(server: StdioSession) -> None:
    p = server.call("get_chain_info")
    assert isinstance(p["last_block_height"], int) and p["last_block_height"] > 0
    assert isinstance(p["last_block_hash"], str) and len(p["last_block_hash"]) == 64
    assert p["total_power_nanopac"] == str(int(p["total_power_nanopac"]))


def test_get_block_v1(server: StdioSession) -> None:
    p = server.call("get_block", {"height": 1, "verbosity": 1})
    assert p["height"] == 1
    assert p["block_time_iso"].startswith("20")
    assert isinstance(p["txs"], list) and p["txs"]
    assert p["txs_total"] == len(p["txs"])
    for tx in p["txs"]:  # v1 txs: id + raw data only
        assert set(tx) == {"id", "data"}, tx


def test_get_block_v2(server: StdioSession) -> None:
    p = server.call("get_block", {"height": 2, "verbosity": 2})
    assert p["height"] == 2
    tx = p["txs"][0]
    assert tx["payload_type"] == 6  # the genesis batch transfer
    assert tx["payload"]["sender"] == TREASURY
    assert "Payload" not in tx  # normalized, not the wire oneof key
    assert tx["value_nanopac"] == str(int(tx["value_nanopac"]))
    assert tx["confirmed"] is True


def test_get_block_v0(server: StdioSession) -> None:
    last = server.call("get_chain_info")["last_block_height"]
    p = server.call("get_block", {"height": last, "verbosity": 0})
    assert p["height"] == last
    assert "txs" not in p
    assert len(p["data"]) > 0


def test_block_hash_height_roundtrip(server: StdioSession) -> None:
    h = server.call("get_block_hash", {"height": 1})["hash"]
    assert isinstance(h, str) and len(h) == 64
    assert server.call("get_block_height", {"hash": h})["height"] == 1


def test_get_account_treasury(server: StdioSession) -> None:
    p = server.call("get_account", {"address": TREASURY})
    assert p["number"] == 0
    assert int(p["balance_nanopac"]) > 0


def test_get_account_seeded(server: StdioSession, seed: Seed) -> None:
    p = server.call("get_account", {"address": seed.sender})
    assert p["address"] == seed.sender
    assert p["number"] >= 1


def test_get_validator_by_number(server: StdioSession) -> None:
    val0 = server.call("get_validator_by_number", {"number": 0})
    assert val0["number"] == 0
    assert val0["stake_nanopac"] == str(int(val0["stake_nanopac"]))


def test_get_validator(server: StdioSession) -> None:
    val0 = server.call("get_validator_by_number", {"number": 0})
    p = server.call("get_validator", {"address": val0["address"]})
    assert p["hash"] == val0["hash"]
    assert p["public_key"].startswith(("public", "tpublic"))


def test_get_public_key_seeded(server: StdioSession, seed: Seed, node: _OwnedNode) -> None:
    # The key registers when the seed commits; wait for it, then the real
    # happy path (the fresh-localnet limitation is gone).
    wait_committed(node.url, seed.txid)
    p = server.call("get_public_key", {"address": seed.sender})
    assert p["public_key"].startswith(("public", "tpublic"))


def test_get_committee_info(server: StdioSession) -> None:
    p = server.call("get_committee_info")
    assert p["committee_size"] >= 1
    assert p["validators_total"] == len(p["validators"]) <= 500
    assert p["total_power_nanopac"] == str(int(p["total_power_nanopac"]))
    assert isinstance(p["protocol_versions"], dict)


def test_get_transaction_v1(server: StdioSession, seed: Seed, node: _OwnedNode) -> None:
    # get_transaction answers only committed txs (pool txs: "not found",
    # v1.17.0). wait_committed waits past the last block: while the seed's
    # block is the last one, the node omits confirmed/confirmations (wire-verified).
    wait_committed(node.url, seed.txid)
    p = server.call("get_transaction", {"id": seed.txid, "verbosity": 1})
    assert p["id"] == seed.txid
    assert p["confirmed"] is True
    assert p["confirmations"] >= 0
    assert p["payload_type"] == 1  # a plain transfer
    assert p["payload"]["amount_nanopac"] == "1000000000"
    # Memo round-trip: the 61-char prompt-injection memo comes back
    # byte-identical, wrapped (proven live).
    assert p["memo"] == {"untrusted_text": SEED_MEMO}
    assert p["public_key"].startswith(("public", "tpublic"))


def test_get_transaction_v2_quirk(server: StdioSession, seed: Seed, node: _OwnedNode) -> None:
    # v1.17.0 quirk (settled live): verbosity 2 answers height/time only.
    wait_committed(node.url, seed.txid)
    p = server.call("get_transaction", {"id": seed.txid, "verbosity": 2})
    assert set(p) <= {"block_height", "block_time", "block_time_iso", "network"}
    assert p["block_height"] >= 2


def test_get_mempool(server: StdioSession, seed: Seed, node: _OwnedNode) -> None:
    # A fresh pool tx (via the wallet sidecar) makes the pool provably
    # non-empty right before the call; localnet commits it within ~15 s, so
    # a committed tx is the other valid outcome.
    txid, _ = send_pool_tx(node, seed)
    p = server.call("get_mempool", {"payload_type": 1})
    assert isinstance(p["txs"], list)
    assert p["txs_total"] == len(p["txs"])
    ids = [t["id"] for t in p["txs"]]
    if txid not in ids:
        wait_committed(node.url, txid, deadline_s=30)


def test_estimate_fee(server: StdioSession) -> None:
    p = server.call("estimate_fee", {"amount": 1_000_000_000, "payload_type": 1})
    assert p["amount_nanopac"] == str(int(p["amount_nanopac"]))
    assert p["fee_nanopac"] == str(int(p["fee_nanopac"]))
    assert int(p["fee_nanopac"]) > 0


def test_check_transaction_seeded(server: StdioSession, seed: Seed, node: _OwnedNode) -> None:
    # A fresh wallet-signed pool tx: valid now, the fixed duplicate category once the node has it.
    txid, raw_hex = send_pool_tx(node, seed, memo="check")
    result = server.call_raw("check_transaction", {"raw_transaction": raw_hex})
    if result.get("isError"):
        err = str(result["content"][0]["text"])
        assert "already submitted" in err, err
        wait_committed(node.url, txid, deadline_s=30)
    else:
        p = json.loads(result["content"][0]["text"])
        assert p["is_valid"] is True, p


def test_get_node_info(server: StdioSession) -> None:
    p = server.call("get_node_info")
    assert p["moniker"] == {"untrusted_text": str(p["moniker"]["untrusted_text"])}
    assert p["started_at_iso"].startswith("20")
    # Server-generated provenance fields: own node, configured label.
    assert p["node_url"] == server.url
    assert p["network"] == "localnet"
    assert p["provenance"] == "configured endpoint"


def test_get_network_info(server: StdioSession) -> None:
    p = server.call("get_network_info")
    # network_name is node free text: wrapped, never bare
    assert p["network_name"] == {"untrusted_text": str(p["network_name"]["untrusted_text"])}
    assert p["connected_peers_count"] >= 0


def test_list_peers(server: StdioSession) -> None:
    p = server.call("list_peers", {})
    assert isinstance(p["peers"], list)
    assert p["peers_total"] == len(p["peers"])


def test_verify_message(server: StdioSession) -> None:
    # A valid ed25519 signature (recorded node answer), checked by the node.
    p = server.call("verify_message", fixture("40-verify_message-valid.json")["request"]["params"])
    assert p["is_valid"] is True


def test_decode_raw_transaction_seeded(server: StdioSession, seed: Seed) -> None:
    p = server.call("decode_raw_transaction", {"raw_transaction": seed.raw_hex})
    assert p["value_nanopac"] == "1000000000"  # 1 PAC
    assert p["payload_type"] == 1
    # Memo round-trip through the decoder: byte-identical, wrapped.
    assert p["memo"] == {"untrusted_text": SEED_MEMO}
    assert p["confirmed"] is False
    assert "block_height" not in p
