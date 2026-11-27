"""Builder tools and the guarded broadcast, over the SDK.

Docker-free: the spy client records every node call, so a guard refusal is
proven to reach the node with ZERO calls, and the wire params are asserted
byte-for-byte. Lying-node answers (mismatched ids, corrupt decodes) fail
closed: nothing fabricated ships, because the model signs against the result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult
from test_server import FakeClient, tool_text

from pactus_chain_mcp.config import Config
from pactus_chain_mcp.rpc import RpcError
from pactus_chain_mcp.server import build_server
from pactus_chain_mcp.validation import bech32m_decode, bech32m_encode

URL = "http://127.0.0.1:9999"
FIXTURES = Path(__file__).parent.parent.parent / "dev" / "fixtures"
# Broadcast attempts in this file write the persistent audit file —
# keep it out of the operator's local/.
_UNIT_STATE_DIR = tempfile.mkdtemp(prefix="pactus-unit-state-")

ADDR_ED25519 = "tpc1rdgtxqzddp58vy9486wnmltq74z7vrd4583le4q"
ADDR_BLS = "tpc1z2z6q7ylz9xkavmwrkw904pr0vvprwg5y9kzqw0"
ADDR_VALIDATOR = "tpc1plz9mhdvxyfv8agf5dj43re9m3meyee5q52wzmv"
ADDR_RECEIVER_31 = "tpc1rj65g93q7lpdq0366vst22l7va9d26j3ls23x9s"
_PK5 = bech32m_decode("tpublic1rfj66ha4d08alt2auet7vy6wctnfx28k5hzzmtp5lysdwmu99hg5scpg5ya")
assert _PK5 is not None
# Same key payload, type byte 1: a BLS-format key for the tpublic HRP.
PUBKEY_BLS = bech32m_encode("tpublic", [1] + _PK5[1][1:])

_F31 = json.loads((FIXTURES / "31-get_raw_transfer_transaction.json").read_text())
BUILT_31 = _F31["response"]["body"]["result"]  # {"raw_transaction": ...} — no id on the wire
_RAW_31 = BUILT_31["raw_transaction"]
_TX_33 = json.loads((FIXTURES / "33-decode_raw_transaction.json").read_text())["response"]["body"][
    "result"
]["transaction"]
_TXID_33 = _TX_33["id"]

M_BROADCAST = "pactus.transaction.broadcast_transaction"
M_RAW_TRANSFER = "pactus.transaction.get_raw_transfer_transaction"
M_RAW_BOND = "pactus.transaction.get_raw_bond_transaction"
M_RAW_UNBOND = "pactus.transaction.get_raw_unbond_transaction"
M_RAW_WITHDRAW = "pactus.transaction.get_raw_withdraw_transaction"
M_RAW_BATCH = "pactus.transaction.get_raw_batch_transfer_transaction"
M_DECODE = "pactus.transaction.decode_raw_transaction"


class SpyClient(FakeClient):
    """FakeClient that also records the retry flag of every node call."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.retries: list[bool] = []

    async def post(
        self, method: str, params: dict[str, Any] | None = None, *, retry: bool = True
    ) -> dict[str, Any]:
        self.retries.append(retry)
        return await super().post(method, params, retry=retry)


def make_config(
    network: str = "localnet",
    broadcast: bool = False,
    mainnet_gate: bool = False,
    **guards: Any,
) -> Config:
    return Config(
        URL,
        network,
        None,
        None,
        15.0,
        1024,
        broadcast,
        mainnet_gate,
        broadcast_state_dir=_UNIT_STATE_DIR,
        **guards,
    )


def _run(server: Any, tool: str, args: dict[str, Any]) -> Any:
    async def run() -> Any:
        lifespan = server.settings.lifespan
        assert lifespan is not None
        async with lifespan(server) as _:
            return await server.call_tool(tool, args)

    return asyncio.run(run())


def _call(server: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = _run(server, tool, args)
    assert isinstance(result, CallToolResult)
    assert not result.is_error, result
    return cast("dict[str, Any]", json.loads(tool_text(result)))


def _server(
    routes: dict[str, dict[str, Any]],
    network: str = "localnet",
    broadcast: bool = False,
    mainnet_gate: bool = False,
    error: RpcError | None = None,
    **guards: Any,
) -> tuple[SpyClient, Any]:
    fake = SpyClient(routes=routes, error=error)
    server = build_server(
        make_config(network, broadcast, mainnet_gate, **guards), client_factory=lambda c: fake
    )
    return fake, server


def _decoded_tx(payload_type: int, oneof: str, body: dict[str, Any]) -> dict[str, Any]:
    tx: dict[str, Any] = {
        "id": _TXID_33,
        "version": 1,
        "lock_time": 0,
        "value": 0,
        "fee": 0,
        "payload_type": payload_type,
        "Payload": {oneof: body},
    }
    return tx


# --- the builders ---------------------------------------------------------------


def test_build_transfer_happy_path_contract_and_wire() -> None:
    fake, server = _server(
        {
            M_RAW_TRANSFER: dict(BUILT_31),
            M_DECODE: {"transaction": dict(_TX_33)},
        }
    )
    out = _call(
        server,
        "build_transfer",
        {
            "sender": ADDR_ED25519,
            "receiver": ADDR_RECEIVER_31,
            "amount": 1_000_000_000,
            "fee": 10_000_000,
            "lock_time": 395,
            "memo": "pactus-mcp-probe-unsigned",
        },
    )
    assert out["id"] == _TXID_33
    assert out["raw_transaction"] == _RAW_31
    d = out["decoded"]
    assert d["id"] == _TXID_33
    assert d["value_nanopac"] == "1000000000"
    assert d["fee_nanopac"] == "10000000"
    assert d["memo"] == {"untrusted_text": "pactus-mcp-probe-unsigned"}
    assert d["payload"]["amount_nanopac"] == "1000000000"
    assert d["confirmed"] is False
    assert fake.calls == [M_RAW_TRANSFER, M_DECODE]
    assert fake.params[M_RAW_TRANSFER] == {
        "lock_time": 395,
        "sender": ADDR_ED25519,
        "receiver": ADDR_RECEIVER_31,
        "amount": 1_000_000_000,
        "fee": 10_000_000,
        "memo": "pactus-mcp-probe-unsigned",
    }


@pytest.mark.parametrize(
    "tool, args",
    [
        ("build_transfer", {"sender": ADDR_VALIDATOR, "receiver": ADDR_ED25519, "amount": 1}),
        (
            "build_transfer",
            {"sender": ADDR_ED25519, "receiver": ADDR_ED25519, "amount": 1, "memo": "a" * 65},
        ),
        ("build_bond", {"sender": ADDR_ED25519, "receiver": ADDR_ED25519, "stake": 1}),
        ("build_unbond", {"validator_address": ADDR_ED25519}),
        (
            "build_withdraw",
            {"validator_address": ADDR_ED25519, "account_address": ADDR_ED25519, "amount": 1},
        ),
        (
            "build_batch_transfer",
            {"sender": ADDR_ED25519, "recipients": [{"receiver": ADDR_ED25519, "amount": 1}]},
        ),
    ],
)
def test_builder_refuses_invalid_input_before_any_node_call(
    tool: str, args: dict[str, Any]
) -> None:
    fake, server = _server({})
    with pytest.raises(ToolError):
        _run(server, tool, args)
    assert fake.calls == []


def test_builder_refuses_wrong_network_before_any_node_call() -> None:
    _, server = _server({}, network="mainnet")
    with pytest.raises(ToolError, match="Wrong network prefix"):
        _run(server, "build_transfer", {"sender": ADDR_ED25519, "receiver": ADDR_BLS, "amount": 1})


def test_build_bond_wire_params() -> None:
    fake, server = _server(
        {
            M_RAW_BOND: {"raw_transaction": "00" * 40},
            M_DECODE: {
                "transaction": _decoded_tx(
                    2,
                    "Bond",
                    {
                        "sender": ADDR_ED25519,
                        "receiver": ADDR_VALIDATOR,
                        "stake": 1_000_000_000,
                        "public_key": PUBKEY_BLS,
                        "is_delegated": True,
                        "delegate_owner": ADDR_BLS,
                        "delegate_share": 32,
                        "delegate_expiry": 100,
                    },
                )
            },
        }
    )
    out = _call(
        server,
        "build_bond",
        {
            "sender": ADDR_ED25519,
            "receiver": ADDR_VALIDATOR,
            "stake": 1_000_000_000,
            "public_key": PUBKEY_BLS,
            "memo": "bond-memo",
            "delegate_owner": ADDR_BLS,
            "delegate_share": 32,
            "delegate_expiry": 100,
        },
    )
    assert fake.params[M_RAW_BOND] == {
        "lock_time": 0,
        "sender": ADDR_ED25519,
        "receiver": ADDR_VALIDATOR,
        "stake": 1_000_000_000,
        "public_key": PUBKEY_BLS,
        "fee": 0,
        "memo": "bond-memo",
        "delegate_owner": ADDR_BLS,
        "delegate_share": 32,
        "delegate_expiry": 100,
    }
    assert out["decoded"]["payload"]["stake_nanopac"] == "1000000000"
    assert out["decoded"]["payload"]["delegate_share_nanopac"] == "32"


def test_build_unbond_wire_has_no_fee_or_amount() -> None:
    fake, server = _server(
        {
            M_RAW_UNBOND: {"raw_transaction": "00" * 40},
            M_DECODE: {
                "transaction": _decoded_tx(
                    4, "Unbond", {"validator": ADDR_VALIDATOR, "delegate_owner": ADDR_BLS}
                )
            },
        }
    )
    _call(server, "build_unbond", {"validator_address": ADDR_VALIDATOR, "delegate_owner": ADDR_BLS})
    assert fake.params[M_RAW_UNBOND] == {
        "lock_time": 0,
        "validator_address": ADDR_VALIDATOR,
        "memo": "",
        "delegate_owner": ADDR_BLS,
    }


def test_build_withdraw_wire_params() -> None:
    fake, server = _server(
        {
            M_RAW_WITHDRAW: {"raw_transaction": "00" * 40},
            M_DECODE: {
                "transaction": _decoded_tx(
                    5,
                    "Withdraw",
                    {
                        "validator_address": ADDR_VALIDATOR,
                        "account_address": ADDR_ED25519,
                        "amount": 7,
                    },
                )
            },
        }
    )
    _call(
        server,
        "build_withdraw",
        {
            "validator_address": ADDR_VALIDATOR,
            "account_address": ADDR_ED25519,
            "amount": 7,
            "fee": 3,
        },
    )
    assert fake.params[M_RAW_WITHDRAW] == {
        "lock_time": 0,
        "validator_address": ADDR_VALIDATOR,
        "account_address": ADDR_ED25519,
        "amount": 7,
        "fee": 3,
        "memo": "",
    }


def test_build_batch_transfer_wire_params() -> None:
    recipients = [
        {"receiver": ADDR_ED25519, "amount": 1},
        {"receiver": ADDR_BLS, "amount": 2},
    ]
    fake, server = _server(
        {
            M_RAW_BATCH: {"raw_transaction": "00" * 40},
            M_DECODE: {
                "transaction": _decoded_tx(
                    6,
                    "BatchTransfer",
                    {"sender": ADDR_ED25519, "recipients": recipients},
                )
            },
        }
    )
    _call(server, "build_batch_transfer", {"sender": ADDR_ED25519, "recipients": recipients})
    assert fake.params[M_RAW_BATCH] == {
        "lock_time": 0,
        "sender": ADDR_ED25519,
        "recipients": recipients,
        "fee": 0,
        "memo": "",
    }
    # the wire copy must not alias the caller's list
    assert fake.params[M_RAW_BATCH]["recipients"] is not recipients


# --- the lying node fails closed ------------------------------------------------


def test_builder_fails_closed_when_builder_id_disagrees_with_decode() -> None:
    _, server = _server(
        {
            M_RAW_TRANSFER: {"raw_transaction": _RAW_31, "id": "ab" * 32},
            M_DECODE: {"transaction": dict(_TX_33)},
        }
    )
    with pytest.raises(ToolError, match="disagree"):
        _run(server, "build_transfer", {"sender": ADDR_ED25519, "receiver": ADDR_BLS, "amount": 1})


@pytest.mark.parametrize("raw", ["zz", "abc", ""])
def test_builder_fails_closed_on_bad_raw_answer(raw: str) -> None:
    _, server = _server({M_RAW_TRANSFER: {"raw_transaction": raw}})
    with pytest.raises(ToolError, match="raw transaction hex"):
        _run(server, "build_transfer", {"sender": ADDR_ED25519, "receiver": ADDR_BLS, "amount": 1})


def test_builder_fails_closed_when_builder_omits_raw() -> None:
    _, server = _server({M_RAW_TRANSFER: {}})
    with pytest.raises(ToolError, match="did not return a raw transaction"):
        _run(server, "build_transfer", {"sender": ADDR_ED25519, "receiver": ADDR_BLS, "amount": 1})


def test_builder_fails_closed_on_corrupt_decode() -> None:
    _, server = _server(
        {
            M_RAW_TRANSFER: {"raw_transaction": _RAW_31},
            M_DECODE: {"transaction": {"id": _TXID_33, "value": "one"}},
        }
    )
    with pytest.raises(ToolError, match="cannot read safely"):
        _run(server, "build_transfer", {"sender": ADDR_ED25519, "receiver": ADDR_BLS, "amount": 1})


def test_builder_fails_closed_when_decode_omits_transaction() -> None:
    _, server = _server(
        {
            M_RAW_TRANSFER: {"raw_transaction": _RAW_31},
            M_DECODE: {},
        }
    )
    with pytest.raises(ToolError, match="did not return a transaction"):
        _run(server, "build_transfer", {"sender": ADDR_ED25519, "receiver": ADDR_BLS, "amount": 1})


def test_builder_fails_closed_when_decode_id_is_not_64_hex() -> None:
    _, server = _server(
        {
            M_RAW_TRANSFER: {"raw_transaction": _RAW_31},
            M_DECODE: {"transaction": {"id": "xyz"}},
        }
    )
    with pytest.raises(ToolError, match="64 lowercase hex"):
        _run(server, "build_transfer", {"sender": ADDR_ED25519, "receiver": ADDR_BLS, "amount": 1})


# --- broadcast guards -------------------------------------------------------------


def test_broadcast_refused_when_disabled_without_node_call() -> None:
    fake, server = _server({M_BROADCAST: {"id": _TXID_33}})
    with pytest.raises(ToolError, match="PACTUS_ENABLE_BROADCAST=1"):
        _run(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    assert fake.calls == []


def test_broadcast_refused_on_mainnet_without_second_gate() -> None:
    fake, server = _server({M_BROADCAST: {"id": _TXID_33}}, network="mainnet", broadcast=True)
    with pytest.raises(ToolError, match="PACTUS_ALLOW_MAINNET_BROADCAST=1"):
        _run(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    assert fake.calls == []


def test_broadcast_allowed_on_mainnet_with_both_gates() -> None:
    # Mainnet also needs the spending cap; the canned decode of the
    # the recorded probe transfer spends 1_010_000_000 nanopac (value plus fee).
    fake, server = _server(
        {M_BROADCAST: {"id": _TXID_33}, M_DECODE: {"transaction": dict(_TX_33)}},
        network="mainnet",
        broadcast=True,
        mainnet_gate=True,
        broadcast_max_nano=1_010_000_000,
    )
    out = _call(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    assert out == {
        "id": _TXID_33,
        "network": "mainnet",
    }  # the answer says which network the tx went to
    assert fake.calls == [M_DECODE, M_BROADCAST]


def test_broadcast_refused_on_bad_hex_without_node_call() -> None:
    fake, server = _server({}, broadcast=True)
    with pytest.raises(ToolError, match="raw transaction hex"):
        _run(server, "broadcast_transaction", {"raw_transaction": "zz", "confirm": True})
    assert fake.calls == []


def test_broadcast_refuses_oversized_hex_without_node_call() -> None:
    fake, server = _server({}, broadcast=True)
    with pytest.raises(ToolError, match="raw transaction hex"):
        _run(
            server,
            "broadcast_transaction",
            {"raw_transaction": "ab" * 16_385, "confirm": True},
        )
    assert fake.calls == []


@pytest.mark.parametrize(
    "args", [{"raw_transaction": _RAW_31}, {"raw_transaction": _RAW_31, "confirm": False}]
)
def test_broadcast_refused_without_confirm_static(args: dict[str, Any]) -> None:
    fake, server = _server({M_BROADCAST: {"id": _TXID_33}}, broadcast=True)
    with pytest.raises(ToolError, match="confirm is false, nothing was sent"):
        _run(server, "broadcast_transaction", args)
    # the static refusal makes ZERO node calls
    assert fake.calls == []


def test_broadcast_happy_path_sends_signed_hex_once_without_retry() -> None:
    fake, server = _server({M_BROADCAST: {"id": _TXID_33}}, broadcast=True)
    out = _call(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    assert out == {
        "id": _TXID_33,
        "network": "localnet",
    }  # the answer says which network the tx went to
    assert fake.calls == [M_BROADCAST]
    assert fake.params[M_BROADCAST] == {"signed_raw_transaction": _RAW_31}
    assert fake.retries == [False]  # a write is never auto-retried


def test_broadcast_second_attempt_within_60s_is_rate_limited() -> None:
    fake, server = _server({M_BROADCAST: {"id": _TXID_33}}, broadcast=True)
    _call(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    with pytest.raises(ToolError, match="Rate limited"):
        _run(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    assert fake.calls.count(M_BROADCAST) == 1  # the node saw exactly one write


def test_broadcast_concurrent_pair_has_exactly_one_winner() -> None:
    fake, server = _server({M_BROADCAST: {"id": _TXID_33}}, broadcast=True)

    async def attempt() -> str:
        try:
            await _call_in_lifespan(
                server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True}
            )
            return "ok"
        except ToolError as exc:
            return str(exc)

    async def run() -> list[str]:
        lifespan = server.settings.lifespan
        assert lifespan is not None
        async with lifespan(server) as _:
            return list(await asyncio.gather(attempt(), attempt()))

    outcomes = asyncio.run(run())
    assert outcomes.count("ok") == 1
    assert any("Rate limited" in o for o in outcomes)
    assert fake.calls.count(M_BROADCAST) == 1
    assert fake.retries.count(False) == 1


async def _call_in_lifespan(server: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = await server.call_tool(tool, args)
    assert isinstance(result, CallToolResult)
    assert not result.is_error, result
    return cast("dict[str, Any]", json.loads(tool_text(result)))


def test_broadcast_node_error_propagates_and_burns_the_slot() -> None:
    fake, server = _server({}, broadcast=True, error=RpcError("boom: tx rejected"))
    with pytest.raises(ToolError, match="boom: tx rejected"):
        _run(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    assert fake.calls == [M_BROADCAST]
    with pytest.raises(ToolError, match="Rate limited"):
        _run(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    assert fake.calls.count(M_BROADCAST) == 1


def test_broadcast_refused_when_node_omits_id() -> None:
    fake, server = _server({M_BROADCAST: {}}, broadcast=True)
    with pytest.raises(ToolError, match="did not return a transaction id"):
        _run(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    assert fake.calls == [M_BROADCAST]


def test_broadcast_refused_when_node_id_is_not_64_hex() -> None:
    fake, server = _server({M_BROADCAST: {"id": "xyz"}}, broadcast=True)
    with pytest.raises(ToolError, match="64 lowercase hex"):
        _run(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})


def test_broadcast_audit_lines_and_payload_absence(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="pactus_chain_mcp.server")
    # a refused attempt (disabled) and an allowed one, on separate servers
    _, ref = _server({M_BROADCAST: {"id": _TXID_33}})
    with pytest.raises(ToolError):
        _run(ref, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    fake, ok = _server({M_BROADCAST: {"id": _TXID_33}}, broadcast=True)
    _call(ok, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    messages = [r.getMessage() for r in caplog.records]
    assert any("outcome=refused:disabled" in m and "txid=-" in m for m in messages)
    allowed = [m for m in messages if "outcome=allowed" in m]
    assert len(allowed) == 1
    assert f"txid={_TXID_33}" in allowed[0] and "network=localnet" in allowed[0]
    # the payload never reaches the log
    assert fake.params[M_BROADCAST]["signed_raw_transaction"] not in "\n".join(messages)


def test_broadcast_audit_logs_every_refusal_outcome(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="pactus_chain_mcp.server")
    fake, server = _server({}, network="mainnet", broadcast=True)  # mainnet gate refused
    with pytest.raises(ToolError):
        _run(server, "broadcast_transaction", {"raw_transaction": _RAW_31, "confirm": True})
    messages = [r.getMessage() for r in caplog.records]
    assert any("outcome=refused:mainnet" in m for m in messages)
    assert fake.calls == []


def test_broadcast_not_ready_logs_audit_line(caplog: pytest.LogCaptureFixture) -> None:
    """The one refusal path outside the lifespan: it still gets an audit line."""
    caplog.set_level(logging.INFO, logger="pactus_chain_mcp.server")
    fake, server = _server({M_BROADCAST: {"id": _TXID_33}}, broadcast=True)

    async def call() -> None:
        with pytest.raises(ToolError, match="not ready"):
            await server.call_tool(
                "broadcast_transaction",
                {"raw_transaction": _RAW_31, "confirm": True},
            )

    asyncio.run(call())
    messages = [r.getMessage() for r in caplog.records]
    assert any("outcome=refused:not-ready" in m and "txid=-" in m for m in messages)
    assert fake.calls == []
