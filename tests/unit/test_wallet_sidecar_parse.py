"""The wallet-sidecar output parser (integration conftest::_wallet_send_result),
checked Docker-free: the parse decision is where a retry could double-spend,
so the decision itself must be unit-covered (abuse suite)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).parents[2]


def _load() -> Any:
    path = _REPO / "tests" / "integration" / "conftest.py"
    spec = importlib.util.spec_from_file_location("it_conftest_parse", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # The conftest defines dataclasses, and dataclass() resolves
    # sys.modules[cls.__module__]: register before exec or it finds None.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_mod = _load()
parse = _mod._wallet_send_result

HEX = (
    "00018c01000080ade204107061637475732d6d63702d70726f626501036a166009ad0d0ec216a7d3"
    "a7bfac1ea8bcc1b6b40396a882c41ef85a07c75a6416a57fcce95aad4a3f8094ebdc03a6b0ba44a0"
    "6c2652d6a20de8fc2fdb4eb9fdc07b43cdca34703162ae510131d6015d6dd4ee5085f9306c643ee3"
)
TXID = "9818ba130d513d60ce0ea8ae0d5260334750e930542cfe83613140b621fd424d"


def test_success_output_returns_the_pair() -> None:
    out = (
        "Transaction Details:\n   Type   : Transfer\n\n"
        "Transaction signed successfully\n"
        f"   Signed transaction data: {HEX}\n\n"
        "Transaction broadcast successfully!\n"
        f"   Transaction ID: {TXID}\n"
    )
    assert parse(out) == (TXID, HEX)


def test_recorded_fixture_body_returns_the_pair() -> None:
    # The body recorded against the live node in a prior session: the real shape.
    body = json.loads((_REPO / "dev" / "fixtures" / "wallet-send-transfer.json").read_text())[
        "response"
    ]["body"]
    result = parse(body)
    assert result is not None
    txid, signed = result
    assert len(txid) == 64 and len(signed) >= 64


def test_duplicate_rejection_returns_the_node_named_txid() -> None:
    # Attempt 1's broadcast landed; the deterministic re-sign is refused as a
    # duplicate naming our own txid. The pair must come from that line, not a
    # fresh send.
    out = (
        "Transaction signed successfully\n"
        f"   Signed transaction data: {HEX}\n\n"
        "rpc error: code = Canceled desc = couldn't add to transaction pool: "
        f"the transaction submitted before: {TXID}\n"
    )
    assert parse(out) == (TXID, HEX)


def test_pre_sign_failure_is_a_retry() -> None:
    assert parse("") is None
    assert parse("docker: Error response from daemon: Conflict. name in use.\n") is None


def test_other_broadcast_rejection_raises() -> None:
    # Signed, but the node refused the tx (funds, pool rules): a retry here
    # would sign again and could spend twice. The parser must raise, not retry.
    out = (
        "Transaction signed successfully\n"
        f"   Signed transaction data: {HEX}\n\n"
        "rpc error: code = Canceled desc = couldn't add to transaction pool: "
        "insufficient funds\n"
    )
    with pytest.raises(_mod.FixtureError, match="broadcast rejected"):
        parse(out)
