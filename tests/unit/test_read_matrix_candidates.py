"""Account candidates the read matrix derives from shaped transaction payloads."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

DEV = Path(__file__).parent.parent.parent / "dev"


@pytest.fixture(scope="module")
def matrix() -> Any:
    sys.path.insert(0, str(DEV))
    try:
        spec = importlib.util.spec_from_file_location("read_matrix", DEV / "read_matrix.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(DEV))
    return mod


def test_transfer_sender_and_receiver_are_candidates(matrix: Any) -> None:
    txs = [{"payload": {"sender": "pc1a", "receiver": "pc1b", "amount_pac": 1.0}}]
    assert matrix._collect_candidates(txs) == ["pc1a", "pc1b"]


def test_batch_transfer_recipients_are_candidates(matrix: Any) -> None:
    txs = [
        {
            "payload": {
                "sender": "000000000000000000000000000000000000000000",
                "recipients": [{"receiver": "pc1z"}, {"receiver": "pc1r"}],
            }
        }
    ]
    assert matrix._collect_candidates(txs)[1:] == ["pc1z", "pc1r"]


def test_bond_and_withdraw_account_fields_are_candidates(matrix: Any) -> None:
    txs = [
        {"payload": {"sender": "pc1s", "receiver": "pc1v", "delegate_owner": "pc1o"}},
        {"payload": {"validator_address": "pc1v", "account_address": "pc1w"}},
    ]
    assert matrix._collect_candidates(txs) == ["pc1s", "pc1v", "pc1o", "pc1w"]


def test_malformed_payloads_yield_no_candidates(matrix: Any) -> None:
    txs = [
        {"payload": "not a dict"},
        {"payload": {"recipients": "not a list", "receiver": 7}},
        {"payload": {"recipients": [None, {"receiver": 3}]}},
        {},
    ]
    assert matrix._collect_candidates(txs) == []
