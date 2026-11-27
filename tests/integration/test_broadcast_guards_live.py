"""The spend guards proven LIVE on the localnet node.

The unit layer proves the guard arithmetic with a fake client; this layer
proves the wire contract live: a guarded send at the cap commits with exact
balance arithmetic, an over-cap or off-allowlist send never reaches the node,
and the daily total survives a server restart in the state file.
"""

from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from conftest import (
    TREASURY,
    NodeSet,
    Seed,
    StdioSession,
    _OwnedNode,
    _rpc,
    _spawn_session,
    _wallet_send,
    ed25519_address,
    sign_tx,
    tx_id_of,
    wait_committed,
)

pytestmark = pytest.mark.integration

FUND_NANO = 20_000_000  # 0.02 PAC per fresh signer
AMOUNT_NANO = 1_000_000
FEE_NANO = 10_000_000
SPEND_NANO = AMOUNT_NANO + FEE_NANO  # the guard counts outputs plus fee


def _balance(url: str, address: str) -> int:
    inner = _rpc(url, "pactus.blockchain.get_account", {"address": address}).get("account")
    balance = inner.get("balance") if isinstance(inner, dict) else None
    assert isinstance(balance, int) and not isinstance(balance, bool)
    return balance


def _fund(node: _OwnedNode, seed: Seed, receiver: str, memo: str) -> None:
    txid, _ = _wallet_send(node, seed.sender, "0.02", memo, receiver=receiver)
    wait_committed(node.url, txid)
    assert _balance(node.url, receiver) == FUND_NANO


def _guarded_session(
    nodes: NodeSet,
    tmp_path: Path,
    *,
    cap: str,
    allow: str = "",
    daily: str = "",
) -> StdioSession:
    extra: dict[str, str] = {
        "PACTUS_ENABLE_BROADCAST": "1",
        "PACTUS_BROADCAST_MAX_NANOPAC": cap,
        "PACTUS_BROADCAST_STATE_DIR": str(tmp_path),
    }
    if allow:
        extra["PACTUS_BROADCAST_ALLOW_ADDRESSES"] = allow
    if daily:
        extra["PACTUS_BROADCAST_DAILY_MAX_NANOPAC"] = daily
    return _spawn_session(nodes.main.url, "localnet", None, None, extra)


def _build_signed(seed: bytes, session: StdioSession, receiver: str, memo: str) -> str:
    sender = ed25519_address(seed)
    out = session.call(
        "build_transfer",
        {
            "sender": sender,
            "receiver": receiver,
            "amount": AMOUNT_NANO,
            "fee": FEE_NANO,
            "memo": memo,
        },
    )
    signed, addr = sign_tx(seed, out["raw_transaction"])
    assert addr == sender
    return signed


def _assert_never_sent(node: _OwnedNode, signed_hex: str) -> None:
    # the signed hex appends 96 bytes (sig + pubkey) to the unsigned raw
    txid = tx_id_of(signed_hex[: len(signed_hex) - 192])
    with pytest.raises(Exception, match="not found"):
        _rpc(node.url, "pactus.transaction.get_transaction", {"id": txid, "verbosity": 1})


def test_at_cap_send_commits_and_audit_written(nodes: NodeSet, tmp_path: Path) -> None:
    node = nodes.main_node
    assert node is not None and nodes.seeded is not None
    seed = os.urandom(32)
    _fund(node, nodes.seeded, ed25519_address(seed), "guards-fund-1")
    receiver = ed25519_address(os.urandom(32))
    session = _guarded_session(nodes, tmp_path, cap=str(SPEND_NANO), allow=receiver)
    try:
        signed = _build_signed(seed, session, receiver, "guards-at-cap")
        broadcast = session.call(
            "broadcast_transaction", {"raw_transaction": signed, "confirm": True}
        )
        txid = broadcast["id"]
        assert broadcast["network"] == "localnet"  # the answer says which network the tx went to
        wait_committed(node.url, txid)
        # exact arithmetic: funded 0.02 PAC, spent AMOUNT plus the explicit FEE
        assert _balance(node.url, ed25519_address(seed)) == FUND_NANO - SPEND_NANO
        assert _balance(node.url, receiver) == AMOUNT_NANO
        audit = (tmp_path / "broadcast_audit.log").read_text()
        assert f"outcome=allowed txid={txid} network=localnet" in audit
        # no daily cap set: no daily state file may exist
        assert not (tmp_path / "broadcast_daily_localnet.json").exists()
    finally:
        session.close()


def test_over_cap_refused_and_node_never_sees_it(nodes: NodeSet, tmp_path: Path) -> None:
    node = nodes.main_node
    assert node is not None and nodes.seeded is not None
    seed = os.urandom(32)
    sender = ed25519_address(seed)
    _fund(node, nodes.seeded, sender, "guards-fund-2")
    session = _guarded_session(nodes, tmp_path, cap=str(SPEND_NANO - 1))
    try:
        signed = _build_signed(seed, session, TREASURY, "guards-over-cap")
        err = session.call_error(
            "broadcast_transaction", {"raw_transaction": signed, "confirm": True}
        )
        assert "Spending cap" in err and f"costs {SPEND_NANO} nanopac" in err
        _assert_never_sent(node, signed)
        assert _balance(node.url, sender) == FUND_NANO  # nothing moved
        assert "outcome=refused:over-cap" in (tmp_path / "broadcast_audit.log").read_text()
    finally:
        session.close()


def test_off_allowlist_refused_and_node_never_sees_it(nodes: NodeSet, tmp_path: Path) -> None:
    node = nodes.main_node
    assert node is not None and nodes.seeded is not None
    seed = os.urandom(32)
    sender = ed25519_address(seed)
    _fund(node, nodes.seeded, sender, "guards-fund-3")
    receiver = ed25519_address(os.urandom(32))
    other = ed25519_address(os.urandom(32))
    session = _guarded_session(nodes, tmp_path, cap=str(SPEND_NANO), allow=other)
    try:
        signed = _build_signed(seed, session, receiver, "guards-off-list")
        err = session.call_error(
            "broadcast_transaction", {"raw_transaction": signed, "confirm": True}
        )
        assert "Destination allowlist" in err and receiver in err
        _assert_never_sent(node, signed)
        assert _balance(node.url, sender) == FUND_NANO  # nothing moved
        assert "outcome=refused:allowlist" in (tmp_path / "broadcast_audit.log").read_text()
    finally:
        session.close()


def test_daily_cap_persists_across_a_server_restart(nodes: NodeSet, tmp_path: Path) -> None:
    node = nodes.main_node
    assert node is not None and nodes.seeded is not None
    daily_cap = "20000000"  # one 11M spend fits, the second does not
    # Session A spends 11M; the state file records it.
    seed_a = os.urandom(32)
    sender_a = ed25519_address(seed_a)
    receiver_a = ed25519_address(os.urandom(32))
    _fund(node, nodes.seeded, sender_a, "guards-fund-4")
    session_a = _guarded_session(
        nodes, tmp_path, cap=str(SPEND_NANO), allow=receiver_a, daily=daily_cap
    )
    try:
        signed_a = _build_signed(seed_a, session_a, receiver_a, "guards-daily-a")
        broadcast = session_a.call(
            "broadcast_transaction", {"raw_transaction": signed_a, "confirm": True}
        )
        wait_committed(node.url, broadcast["id"])
        assert f'"total": {SPEND_NANO}' in (tmp_path / "broadcast_daily_localnet.json").read_text()
    finally:
        session_a.close()
    # Session B: a fresh server on the SAME state dir. Its preflight finds the
    # existing file; the second 11M spend must be refused (11M + 11M > 20M) —
    # the total survived the restart.
    seed_b = os.urandom(32)
    session_b = _guarded_session(
        nodes, tmp_path, cap=str(SPEND_NANO), allow=TREASURY, daily=daily_cap
    )
    try:
        signed_b = _build_signed(seed_b, session_b, TREASURY, "guards-daily-b")
        err = session_b.call_error(
            "broadcast_transaction", {"raw_transaction": signed_b, "confirm": True}
        )
        assert "Daily spending cap" in err and f"{SPEND_NANO} nanopac already spent" in err
        _assert_never_sent(node, signed_b)
    finally:
        session_b.close()
    audit = (tmp_path / "broadcast_audit.log").read_text()
    assert "outcome=allowed" in audit
    assert "outcome=refused:daily-cap" in audit


def test_daily_cap_survives_two_concurrent_servers(nodes: NodeSet, tmp_path: Path) -> None:
    # Two live servers share one state dir (two AI clients, one operator).
    # Both fire at once: each process keeps its own 60 s gate, so only the
    # file-backed daily total, under the cross-process lock, decides who gets
    # through. Without the lock both read zero, both pass, both commit.
    node = nodes.main_node
    assert node is not None and nodes.seeded is not None
    seed_a = os.urandom(32)
    seed_b = os.urandom(32)
    sender_a = ed25519_address(seed_a)
    sender_b = ed25519_address(seed_b)
    receiver_a = ed25519_address(os.urandom(32))
    receiver_b = ed25519_address(os.urandom(32))
    _fund(node, nodes.seeded, sender_a, "guards-fund-5")
    _fund(node, nodes.seeded, sender_b, "guards-fund-6")
    allow = f"{receiver_a},{receiver_b}"
    session_a = _guarded_session(
        nodes, tmp_path, cap=str(SPEND_NANO), allow=allow, daily=str(SPEND_NANO)
    )
    session_b = _guarded_session(
        nodes, tmp_path, cap=str(SPEND_NANO), allow=allow, daily=str(SPEND_NANO)
    )
    try:
        signed_a = _build_signed(seed_a, session_a, receiver_a, "guards-race-a")
        signed_b = _build_signed(seed_b, session_b, receiver_b, "guards-race-b")
        barrier = threading.Barrier(2)

        def fire(session: StdioSession, signed: str) -> dict[str, Any]:
            barrier.wait()
            # call_raw returns the CallToolResult: {'content', 'isError', ...}
            return session.call_raw(
                "broadcast_transaction", {"raw_transaction": signed, "confirm": True}
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            result_a, result_b = list(
                pool.map(
                    lambda pair: fire(pair[0], pair[1]),
                    [(session_a, signed_a), (session_b, signed_b)],
                )
            )
        results = [result_a, result_b]
        ok = [r for r in results if not r.get("isError")]
        errs = [str(r["content"][0]["text"]) for r in results if r.get("isError")]
        assert len(ok) == 1, results
        assert "Daily spending cap" in errs[0], errs
        txid = str(json.loads(ok[0]["content"][0]["text"])["id"])
        wait_committed(node.url, txid)
        # exactly one sender spent: a lost update would show both debited
        bal_a = _balance(node.url, sender_a)
        bal_b = _balance(node.url, sender_b)
        assert sorted([bal_a, bal_b]) == sorted([FUND_NANO, FUND_NANO - SPEND_NANO]), (bal_a, bal_b)
        audit = (tmp_path / "broadcast_audit.log").read_text()
        assert audit.count("outcome=allowed") == 1
        assert audit.count("outcome=refused:daily-cap") == 1
    finally:
        session_a.close()
        session_b.close()
