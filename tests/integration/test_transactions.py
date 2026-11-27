"""Builders + guarded broadcast on the live localnet.

The unit layer proves the guards and the wire params with a fake client; this
layer proves the wire contract live: the decoded answer matches the params
byte-for-byte, the id fact (blake2b-256 of the unsigned bytes) holds on the
real node, the protocol boundaries match (64/65-byte memo, 8/9 recipients),
and the staged happy path spends test funds only after the sign framing is
verified against the node.
"""

from __future__ import annotations

import os

import pytest
from conftest import (
    TREASURY,
    FixtureError,
    Seed,
    StdioSession,
    _OwnedNode,
    _rpc,
    _wallet_send,
    ed25519_address,
    sign_tx,
    tx_id_of,
    wait_committed,
)

from pactus_chain_mcp import rpc

_BROADCAST_ERR_PREFIX = "Error executing tool broadcast_transaction: "

# --- the builders against the live node ---------------------------------------


def test_build_transfer_decoded_matches_params(server: StdioSession) -> None:
    sender = ed25519_address(os.urandom(32))
    receiver = ed25519_address(os.urandom(32))
    out = server.call(
        "build_transfer",
        {
            "sender": sender,
            "receiver": receiver,
            "amount": 123_456_789,
            "fee": 0,
            "memo": "tx-build-check",
        },
    )
    d = out["decoded"]
    assert d["payload"]["sender"] == sender
    assert d["payload"]["receiver"] == receiver
    assert d["payload"]["amount_nanopac"] == "123456789"
    assert d["memo"] == {"untrusted_text": "tx-build-check"}
    # lock_time 0: the node materializes it into a concrete height
    assert isinstance(d.get("lock_time"), int) and d["lock_time"] > 0
    assert int(d["fee_nanopac"]) > 0  # fee 0: the node estimates it
    assert out["id"] == d["id"]
    assert out["raw_transaction"]
    # the id fact, live: blake2b-256 of the unsigned bytes
    assert out["id"] == tx_id_of(out["raw_transaction"])


def test_build_bond_decoded_matches_params(server: StdioSession) -> None:
    validator = server.call("get_validator_by_number", {"number": 0})["address"]
    sender = ed25519_address(os.urandom(32))
    out = server.call(
        "build_bond", {"sender": sender, "receiver": validator, "stake": 1_000_000_000}
    )
    d = out["decoded"]
    assert d["payload"]["receiver"] == validator
    assert d["payload"]["stake_nanopac"] == "1000000000"
    assert out["id"] == tx_id_of(out["raw_transaction"])


def test_build_unbond_decoded_matches_params(server: StdioSession) -> None:
    validator = server.call("get_validator_by_number", {"number": 0})["address"]
    out = server.call("build_unbond", {"validator_address": validator, "memo": "tx-unbond"})
    d = out["decoded"]
    assert d["payload"]["validator"] == validator
    assert d["memo"] == {"untrusted_text": "tx-unbond"}
    assert out["id"] == tx_id_of(out["raw_transaction"])


def test_build_withdraw_decoded_matches_params(server: StdioSession) -> None:
    validator = server.call("get_validator_by_number", {"number": 0})["address"]
    account = ed25519_address(os.urandom(32))
    out = server.call(
        "build_withdraw",
        {"validator_address": validator, "account_address": account, "amount": 5},
    )
    d = out["decoded"]
    assert d["payload"]["validator_address"] == validator
    assert d["payload"]["account_address"] == account
    assert d["payload"]["amount_nanopac"] == "5"
    assert out["id"] == tx_id_of(out["raw_transaction"])


def test_build_batch_transfer_decoded_matches_params(server: StdioSession) -> None:
    sender = ed25519_address(os.urandom(32))
    recipients = [
        {"receiver": ed25519_address(os.urandom(32)), "amount": 11},
        {"receiver": ed25519_address(os.urandom(32)), "amount": 22},
    ]
    out = server.call(
        "build_batch_transfer",
        {"sender": sender, "recipients": recipients, "memo": "tx-batch"},
    )
    d = out["decoded"]
    assert d["payload"]["sender"] == sender
    assert d["memo"] == {"untrusted_text": "tx-batch"}
    assert d["payload"]["recipients"] == [
        {"receiver": recipients[0]["receiver"], "amount_nanopac": "11", "amount_pac": 11 / 1e9},
        {"receiver": recipients[1]["receiver"], "amount_nanopac": "22", "amount_pac": 22 / 1e9},
    ]
    assert out["id"] == tx_id_of(out["raw_transaction"])


def test_node_boundary_memo_64_accepted_65_refused(node: _OwnedNode) -> None:
    """The live 64-byte memo boundary, reached by design past the client
    gate: direct JSON-RPC, no MCP validation in between. v1.17.0
    check_transaction does NOT run BasicCheck (recorded node answer: an unsigned tx
    from a funded account answers is_valid true) — the POOL runs it at
    broadcast time, and the memo check sits BEFORE the signature check, so
    the unfunded unsigned probes get boundary-specific refusals: 65 bytes
    -> 'memo length exceeded: 65', the 64-byte control -> 'no public key'
    (proof it passed the memo check). The builders run no checks at all."""
    params = {
        "lock_time": 0,
        "sender": ed25519_address(os.urandom(32)),
        "receiver": ed25519_address(os.urandom(32)),
        "amount": 1,
        "fee": 0,
    }
    ok = _rpc(
        node.url, "pactus.transaction.get_raw_transfer_transaction", {**params, "memo": "a" * 64}
    )
    assert "raw_transaction" in ok
    over = _rpc(
        node.url, "pactus.transaction.get_raw_transfer_transaction", {**params, "memo": "a" * 65}
    )
    assert "raw_transaction" in over  # the builder does not check
    with pytest.raises(FixtureError, match="memo length exceeded: 65"):
        _rpc(
            node.url,
            "pactus.transaction.broadcast_transaction",
            {"signed_raw_transaction": over["raw_transaction"]},
        )
    with pytest.raises(FixtureError, match="no public key"):
        _rpc(
            node.url,
            "pactus.transaction.broadcast_transaction",
            {"signed_raw_transaction": ok["raw_transaction"]},
        )
    # neither probe reached the pool: nothing to commit, nothing to find
    for raw in (ok["raw_transaction"], over["raw_transaction"]):
        with pytest.raises(FixtureError, match="not found"):
            _rpc(
                node.url,
                "pactus.transaction.get_transaction",
                {"id": tx_id_of(raw), "verbosity": 1},
            )


def test_node_boundary_batch_8_recipients_accepted_9_refused(node: _OwnedNode, seed: Seed) -> None:
    """The live 8-recipient wire cap (maxBatchRecipients), enforced at
    DECODE — a 9-recipient raw cannot even be read back, so
    check_transaction refuses it before any state check. The builders run
    no checks, so 9 builds. The accept side is proven end to end: the
    node's full check answers is_valid true for the same 8 recipients from
    the funded fixture sender."""
    params = {
        "lock_time": 0,
        "sender": ed25519_address(os.urandom(32)),
        "fee": 0,
    }
    eight = [{"receiver": ed25519_address(os.urandom(32)), "amount": 1} for _ in range(8)]
    ok = _rpc(
        node.url,
        "pactus.transaction.get_raw_batch_transfer_transaction",
        {**params, "recipients": eight},
    )
    assert "raw_transaction" in ok
    funded = _rpc(
        node.url,
        "pactus.transaction.get_raw_batch_transfer_transaction",
        {**params, "sender": seed.sender, "recipients": eight},
    )
    check = _rpc(
        node.url,
        "pactus.transaction.check_transaction",
        {"raw_transaction": funded["raw_transaction"]},
    )
    assert check.get("is_valid") is True
    nine = [{"receiver": ed25519_address(os.urandom(32)), "amount": 1} for _ in range(9)]
    over = _rpc(
        node.url,
        "pactus.transaction.get_raw_batch_transfer_transaction",
        {**params, "recipients": nine},
    )
    assert "raw_transaction" in over  # the builder does not check
    with pytest.raises(FixtureError, match="too many recipients in batch transfer"):
        _rpc(
            node.url,
            "pactus.transaction.check_transaction",
            {"raw_transaction": over["raw_transaction"]},
        )


# --- the guarded broadcast -------------------------------------------------------


def test_broadcast_refused_without_env_gate(server: StdioSession) -> None:
    """The default (un-gated) stdio server: confirm=true is not enough — the
    operator env gate is the boundary the model cannot flip."""
    seed = os.urandom(32)
    out = server.call(
        "build_transfer",
        {"sender": ed25519_address(seed), "receiver": TREASURY, "amount": 1, "fee": 0},
    )
    err = server.call_error(
        "broadcast_transaction", {"raw_transaction": out["raw_transaction"], "confirm": True}
    )
    assert "PACTUS_ENABLE_BROADCAST=1" in err


def test_broadcast_unsigned_hex_node_refused_no_commit(
    node: _OwnedNode, broadcast_session: StdioSession
) -> None:
    out = broadcast_session.call(
        "build_transfer",
        {
            "sender": ed25519_address(os.urandom(32)),
            "receiver": TREASURY,
            "amount": 1,
            "fee": 0,
            "memo": "tx-never-signed",
        },
    )
    err = broadcast_session.call_error(
        "broadcast_transaction",
        {"raw_transaction": out["raw_transaction"], "confirm": True},
    )
    # the node's refusal reaches the model only as a fixed category message
    assert err.startswith(_BROADCAST_ERR_PREFIX), err
    assert err[len(_BROADCAST_ERR_PREFIX) :] in rpc._NODE_ERROR_MESSAGES.values(), err
    # the node never saw a valid tx: nothing to commit, nothing to find
    with pytest.raises(Exception, match="not found"):
        _rpc(node.url, "pactus.transaction.get_transaction", {"id": out["id"], "verbosity": 1})


def test_broadcast_forged_signature_node_refused_no_commit(
    node: _OwnedNode, broadcast_session: StdioSession
) -> None:
    seed = os.urandom(32)
    out = broadcast_session.call(
        "build_transfer",
        {
            "sender": ed25519_address(seed),
            "receiver": TREASURY,
            "amount": 1,
            "fee": 0,
            "memo": "tx-forged",
        },
    )
    raw = out["raw_transaction"]
    signed, _ = sign_tx(seed, raw)
    forged = (
        signed[: len(raw) + 2]
        + ("0" if signed[len(raw) + 2] != "0" else "1")
        + signed[len(raw) + 3 :]
    )
    err = broadcast_session.call_error(
        "broadcast_transaction", {"raw_transaction": forged, "confirm": True}
    )
    # the forged signature reaches the model only as the fixed invalid-input
    # category — the node's own words never do
    assert err.startswith(_BROADCAST_ERR_PREFIX), err
    assert err[len(_BROADCAST_ERR_PREFIX) :] == rpc._NODE_ERROR_MESSAGES["invalid input"], err
    with pytest.raises(Exception, match="not found"):
        _rpc(node.url, "pactus.transaction.get_transaction", {"id": out["id"], "verbosity": 1})


def test_broadcast_staged_happy_path(
    node: _OwnedNode, seed: Seed, broadcast_session: StdioSession
) -> None:
    """The full spend, staged so a wrong sign framing fails before any money
    moves: build -> id fact -> sign -> the node's decode of the
    SIGNED hex (same id, signature present) -> check is_valid -> broadcast ->
    committed with our memo. Funds flow from the seed sender (>= 5 PAC at
    session start, one 1-PAC seed spend), not from the richest-account wait."""
    funded = seed.sender
    signer_seed = os.urandom(32)
    my_addr = ed25519_address(signer_seed)
    # fund the fresh signer (1 PAC): the only spend before the staged checks
    fund_txid, _ = _wallet_send(node, funded, "1", "tx-fund", receiver=my_addr)
    wait_committed(node.url, fund_txid)

    out = broadcast_session.call(
        "build_transfer",
        {
            "sender": my_addr,
            "receiver": TREASURY,
            "amount": 100_000_000,
            "fee": 0,
            "memo": "pactus-mcp-e2e",
        },
    )
    raw, txid = out["raw_transaction"], out["id"]
    assert txid == tx_id_of(raw)  # (2) the id fact, client-side

    signed_hex, addr = sign_tx(signer_seed, raw)  # (3) the pure-Python signer
    assert addr == my_addr

    decoded = broadcast_session.call("decode_raw_transaction", {"raw_transaction": signed_hex})
    assert decoded["id"] == txid  # (4) signing never changes the id
    assert decoded["signature"]

    check = broadcast_session.call("check_transaction", {"raw_transaction": signed_hex})
    assert check["is_valid"] is True  # (5)

    broadcast = broadcast_session.call(
        "broadcast_transaction", {"raw_transaction": signed_hex, "confirm": True}
    )
    assert broadcast["id"] == txid  # (6)
    assert broadcast["network"] == "localnet"  # (6b) the answer says which network the tx went to

    height = wait_committed(node.url, txid)  # (7)
    assert height > 0
    committed = broadcast_session.call("get_transaction", {"id": txid})
    assert committed["memo"] == {"untrusted_text": "pactus-mcp-e2e"}
    assert committed["confirmed"] is True
