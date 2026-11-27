"""The broadcast spend guards (unit layer).

Docker-free: the spy client returns a canned node decode, so the guard
arithmetic and every fail-closed path are proven without a node. The live
localnet proof (a guarded send that commits) is the integration layer
(test_broadcast_guards_live.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import multiprocessing
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult
from test_broadcast_tools import (
    _RAW_31,
    _TXID_33,
    ADDR_ED25519,
    ADDR_VALIDATOR,
    M_BROADCAST,
    M_DECODE,
    _run,
)
from test_server import FakeClient, tool_text

from pactus_chain_mcp.broadcast_state import (
    acquire_daily_lock,
    audit_log_path,
    daily_lock_path,
    daily_state_path,
    ensure_daily_state,
    load_daily_state,
    release_daily_lock,
    save_daily_state,
    today_utc,
)
from pactus_chain_mcp.config import Config
from pactus_chain_mcp.server import StartupError, build_server, preflight

URL = "http://127.0.0.1:9999"
REPO = Path(__file__).parent.parent.parent

TREASURY = "0" * 42


# --- harness -------------------------------------------------------------------


def make_config(
    network: str,
    state_dir: Path,
    *,
    broadcast: bool = True,
    mainnet_gate: bool = True,
    cap: int | None = None,
    daily_cap: int | None = None,
    allow: frozenset[str] = frozenset(),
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
        broadcast_max_nano=cap,
        broadcast_daily_max_nano=daily_cap,
        broadcast_allow_addresses=allow,
        broadcast_state_dir=str(state_dir),
    )


def _wire_tx(
    payload_type: int,
    oneof: str,
    body: dict[str, Any],
    fee: int = 0,
    txid: str = _TXID_33,
) -> dict[str, Any]:
    return {
        "id": txid,
        "version": 1,
        "lock_time": 0,
        "value": 0,
        "fee": fee,
        "payload_type": payload_type,
        "Payload": {oneof: body},
    }


def _server(
    tmp_path: Path,
    network: str = "localnet",
    *,
    cap: int | None = None,
    daily_cap: int | None = None,
    allow: frozenset[str] = frozenset(),
    routes: dict[str, Any] | None = None,
) -> tuple[FakeClient, Any]:
    """A broadcast-enabled server. `routes` is the full method->answer map:
    the canned node decode (M_DECODE) plus, for the allowed paths, the
    broadcast answer (M_BROADCAST)."""
    fake = FakeClient(routes=routes or {})
    server = build_server(
        make_config(network, tmp_path, cap=cap, daily_cap=daily_cap, allow=allow),
        client_factory=lambda c: fake,
    )
    return fake, server


def _transfer_decode(amount: int, receiver: str, fee: int = 0) -> dict[str, Any]:
    return {
        M_DECODE: {
            "transaction": _wire_tx(
                1, "Transfer", {"sender": ADDR_ED25519, "receiver": receiver, "amount": amount}, fee
            )
        },
        M_BROADCAST: {"id": _TXID_33},
    }


def _call_ok(server: Any, args: dict[str, Any]) -> dict[str, Any]:
    result = _run(server, "broadcast_transaction", args)
    assert isinstance(result, CallToolResult)
    assert not result.is_error, result
    return cast("dict[str, Any]", json.loads(tool_text(result)))


def _refuse(server: Any, args: dict[str, Any], match: str) -> None:
    with pytest.raises(ToolError, match=match):
        _run(server, "broadcast_transaction", args)


ARGS = {"raw_transaction": _RAW_31, "confirm": True}


# --- the per-transaction cap ------------------------------------------------------


def test_mainnet_without_cap_refused_naming_the_var(tmp_path: Path) -> None:
    # Static: before the hex check, before ANY node call. No unlimited fallback.
    fake, server = _server(tmp_path, network="mainnet")
    _refuse(server, ARGS, "PACTUS_BROADCAST_MAX_NANOPAC")
    assert fake.calls == []


def test_testnet_without_cap_is_unchanged(tmp_path: Path) -> None:
    # Guards off: no decode, the write goes straight out.
    fake, server = _server(tmp_path, routes={M_BROADCAST: {"id": _TXID_33}})
    _call_ok(server, ARGS)
    assert fake.calls == [M_BROADCAST]
    assert not (tmp_path / "broadcast_daily_localnet.json").exists()


def test_over_cap_refused_without_any_write(tmp_path: Path) -> None:
    # amount 100 + fee 1 = 101 spend against a 100 cap.
    fake, server = _server(tmp_path, cap=100, routes=_transfer_decode(100, TREASURY, fee=1))
    _refuse(server, ARGS, "Spending cap")
    assert fake.calls == [M_DECODE]  # the node never saw a broadcast


def test_fees_count_toward_the_cap(tmp_path: Path) -> None:
    # The amount alone fits the cap; the fee pushes the spend over it.
    fake, server = _server(tmp_path, cap=100, routes=_transfer_decode(100, TREASURY, fee=1))
    _refuse(server, ARGS, "costs 101 nanopac")
    assert fake.calls == [M_DECODE]


def test_at_cap_allowed(tmp_path: Path) -> None:
    # The spend exactly equals the cap: allowed (an inclusive bound).
    fake, server = _server(tmp_path, cap=101, routes=_transfer_decode(100, TREASURY, fee=1))
    out = _call_ok(server, ARGS)
    assert out == {
        "id": _TXID_33,
        "network": "localnet",
    }  # the answer says which network the tx went to
    assert fake.calls == [M_DECODE, M_BROADCAST]


def test_batch_sum_of_outputs_plus_fee(tmp_path: Path) -> None:
    decode = {
        M_DECODE: {
            "transaction": _wire_tx(
                6,
                "BatchTransfer",
                {
                    "sender": ADDR_ED25519,
                    "recipients": [
                        {"receiver": ADDR_ED25519, "amount": 60},
                        {"receiver": TREASURY, "amount": 60},
                    ],
                },
                fee=1,
            )
        },
        M_BROADCAST: {"id": _TXID_33},
    }
    fake, server = _server(tmp_path, cap=120, routes=decode)
    _refuse(server, ARGS, "Spending cap")  # 60 + 60 + 1 = 121 > 120
    assert fake.calls == [M_DECODE]
    fake2, server2 = _server(tmp_path, cap=121, routes=decode)
    _call_ok(server2, ARGS)  # at-cap: allowed
    assert fake2.calls == [M_DECODE, M_BROADCAST]


def test_unbond_spend_zero_passes_any_cap(tmp_path: Path) -> None:
    decode = {
        M_DECODE: {
            "transaction": _wire_tx(
                4, "Unbond", {"validator": ADDR_VALIDATOR, "delegate_owner": ADDR_ED25519}
            )
        },
        M_BROADCAST: {"id": _TXID_33},
    }
    fake, server = _server(tmp_path, cap=1, routes=decode)
    _call_ok(server, ARGS)
    assert fake.calls == [M_DECODE, M_BROADCAST]


def test_committee_type_refused_under_an_active_guard(tmp_path: Path) -> None:
    decode = {
        M_DECODE: {
            "transaction": _wire_tx(3, "Sortition", {"address": ADDR_ED25519, "proof": "aa"})
        },
        M_BROADCAST: {"id": _TXID_33},
    }
    fake, server = _server(tmp_path, cap=100, routes=decode)
    _refuse(server, ARGS, "not a send the guards can measure")
    assert fake.calls == [M_DECODE]


def test_committee_type_allowed_with_all_guards_off(tmp_path: Path) -> None:
    # No cap, no allowlist: the guard does not decode at all.
    fake, server = _server(tmp_path, routes={M_BROADCAST: {"id": _TXID_33}})
    _call_ok(server, ARGS)
    assert fake.calls == [M_BROADCAST]


def test_corrupt_decode_refused_without_any_write(tmp_path: Path) -> None:
    fake, server = _server(
        tmp_path,
        cap=100,
        routes={M_DECODE: {"transaction": {"id": _TXID_33, "value": "one"}}},
    )
    _refuse(server, ARGS, "cannot read safely")
    assert fake.calls == [M_DECODE]


def test_missing_decode_refused_without_any_write(tmp_path: Path) -> None:
    fake, server = _server(tmp_path, cap=100, routes={})
    _refuse(server, ARGS, "did not return a transaction")
    assert fake.calls == [M_DECODE]


def test_the_decoded_hex_is_the_broadcast_hex(tmp_path: Path) -> None:
    # The caps are decided on the node's decode of
    # the EXACT same signed hex that is then broadcast — one variable, no
    # re-read of the AI parameter.
    fake, server = _server(tmp_path, cap=100, routes=_transfer_decode(10, TREASURY))
    _call_ok(server, ARGS)
    assert fake.params[M_DECODE]["raw_transaction"] == _RAW_31
    assert (
        fake.params[M_BROADCAST]["signed_raw_transaction"]
        == fake.params[M_DECODE]["raw_transaction"]
    )
    assert fake.calls == [M_DECODE, M_BROADCAST]


def test_bond_spend_is_stake_plus_fee(tmp_path: Path) -> None:
    decode = {
        M_DECODE: {
            "transaction": _wire_tx(
                2,
                "Bond",
                {"sender": ADDR_ED25519, "receiver": ADDR_VALIDATOR, "stake": 90},
                fee=10,
            )
        },
        M_BROADCAST: {"id": _TXID_33},
    }
    fake, server = _server(tmp_path, cap=99, routes=decode)
    _refuse(server, ARGS, "costs 100 nanopac")
    fake2, server2 = _server(tmp_path, cap=100, routes=decode)
    _call_ok(server2, ARGS)
    assert fake2.calls == [M_DECODE, M_BROADCAST]


def test_withdraw_spend_is_amount_plus_fee(tmp_path: Path) -> None:
    decode = {
        M_DECODE: {
            "transaction": _wire_tx(
                5,
                "Withdraw",
                {"validator_address": ADDR_VALIDATOR, "account_address": TREASURY, "amount": 5},
                fee=5,
            )
        },
        M_BROADCAST: {"id": _TXID_33},
    }
    fake, server = _server(tmp_path, cap=9, routes=decode)
    _refuse(server, ARGS, "costs 10 nanopac")
    assert fake.calls == [M_DECODE]


# --- the destination allowlist ------------------------------------------------------


def test_destination_not_on_allowlist_refused(tmp_path: Path) -> None:
    fake, server = _server(
        tmp_path,
        cap=100,
        allow=frozenset({ADDR_ED25519}),
        routes=_transfer_decode(10, TREASURY),
    )
    _refuse(server, ARGS, "Destination allowlist")
    assert fake.calls == [M_DECODE]
    assert "not allowlisted: " + TREASURY in _audit_text(tmp_path)


def test_destination_on_allowlist_allowed(tmp_path: Path) -> None:
    fake, server = _server(
        tmp_path,
        cap=100,
        allow=frozenset({TREASURY}),
        routes=_transfer_decode(10, TREASURY),
    )
    _call_ok(server, ARGS)
    assert fake.calls == [M_DECODE, M_BROADCAST]


def test_batch_one_bad_recipient_refuses_whole_tx(tmp_path: Path) -> None:
    decode = {
        M_DECODE: {
            "transaction": _wire_tx(
                6,
                "BatchTransfer",
                {
                    "sender": ADDR_ED25519,
                    "recipients": [
                        {"receiver": ADDR_ED25519, "amount": 10},
                        {"receiver": TREASURY, "amount": 10},
                    ],
                },
            )
        },
        M_BROADCAST: {"id": _TXID_33},
    }
    fake, server = _server(tmp_path, cap=100, allow=frozenset({ADDR_ED25519}), routes=decode)
    _refuse(server, ARGS, "Destination allowlist")
    assert fake.calls == [M_DECODE]


def test_bond_to_listed_validator_address_allowed(tmp_path: Path) -> None:
    decode = {
        M_DECODE: {
            "transaction": _wire_tx(
                2,
                "Bond",
                {"sender": ADDR_ED25519, "receiver": ADDR_VALIDATOR, "stake": 10},
            )
        },
        M_BROADCAST: {"id": _TXID_33},
    }
    fake, server = _server(tmp_path, cap=100, allow=frozenset({ADDR_VALIDATOR}), routes=decode)
    _call_ok(server, ARGS)
    assert fake.calls == [M_DECODE, M_BROADCAST]


def test_allowlist_can_stand_alone_without_a_cap(tmp_path: Path) -> None:
    # The allowlist alone activates the guard (the decode path).
    decode = _transfer_decode(10, TREASURY)
    fake, server = _server(tmp_path, allow=frozenset({TREASURY}), routes=decode)
    _call_ok(server, ARGS)
    assert fake.calls == [M_DECODE, M_BROADCAST]


# --- the daily cap and its state file ------------------------------------------------


def _write_daily(tmp_path: Path, network: str, date: str, total: int) -> None:
    (tmp_path / f"broadcast_daily_{network}.json").write_text(
        json.dumps({"date": date, "total": total})
    )


def test_daily_cap_refuses_over_the_total(tmp_path: Path) -> None:
    _write_daily(tmp_path, "localnet", today_utc(), 95)  # 95 + 10 = 105 > 100
    fake, server = _server(tmp_path, cap=100, daily_cap=100, routes=_transfer_decode(10, TREASURY))
    _refuse(server, ARGS, "Daily spending cap")
    assert fake.calls == [M_DECODE]


def test_daily_cap_allows_at_the_total_and_updates_the_file(tmp_path: Path) -> None:
    _write_daily(tmp_path, "localnet", today_utc(), 90)
    fake, server = _server(tmp_path, cap=100, daily_cap=100, routes=_transfer_decode(10, TREASURY))
    _call_ok(server, ARGS)
    assert fake.calls == [M_DECODE, M_BROADCAST]
    state = json.loads((tmp_path / "broadcast_daily_localnet.json").read_text())
    assert state == {"date": today_utc(), "total": 100}


def test_daily_total_survives_a_server_restart(tmp_path: Path) -> None:
    # Preflight owns file creation; the guard never starts from zero. Session 1
    # spends 60 of a 100 cap; session 2 on the SAME dir must still see the 60.
    ensure_daily_state(daily_state_path(str(tmp_path), "localnet"))
    decode = _transfer_decode(60, TREASURY)
    fake1, server1 = _server(tmp_path, cap=100, daily_cap=100, routes=decode)
    _call_ok(server1, ARGS)
    fake2, server2 = _server(tmp_path, cap=100, daily_cap=100, routes=decode)
    _refuse(server2, ARGS, "Daily spending cap")  # 60 + 60 > 100
    assert fake2.calls == [M_DECODE]


def test_daily_total_resets_on_a_new_utc_day(tmp_path: Path) -> None:
    yesterday = "2000-01-01"
    _write_daily(tmp_path, "localnet", yesterday, 10_000)
    fake, server = _server(tmp_path, cap=100, daily_cap=100, routes=_transfer_decode(10, TREASURY))
    _call_ok(server, ARGS)
    state = json.loads((tmp_path / "broadcast_daily_localnet.json").read_text())
    assert state == {"date": today_utc(), "total": 10}


def test_missing_daily_state_mid_run_refused_naming_the_problem(tmp_path: Path) -> None:
    # Preflight would have created the file; a missing one at send time means
    # the history vanished: never silently start from zero.
    fake, server = _server(tmp_path, cap=100, daily_cap=100, routes=_transfer_decode(10, TREASURY))
    _refuse(server, ARGS, "missing")
    assert fake.calls == [M_DECODE]


def test_corrupt_daily_state_mid_run_refused_naming_the_problem(tmp_path: Path) -> None:
    (tmp_path / "broadcast_daily_localnet.json").write_text("not json")
    fake, server = _server(tmp_path, cap=100, daily_cap=100, routes=_transfer_decode(10, TREASURY))
    _refuse(server, ARGS, "corrupt")
    assert fake.calls == [M_DECODE]


def test_wrong_type_daily_state_mid_run_refused(tmp_path: Path) -> None:
    (tmp_path / "broadcast_daily_localnet.json").write_text('{"date": 7, "total": 3}')
    fake, server = _server(tmp_path, cap=100, daily_cap=100, routes=_transfer_decode(10, TREASURY))
    _refuse(server, ARGS, "corrupt")
    assert fake.calls == [M_DECODE]


def test_daily_state_not_touched_without_a_daily_cap(tmp_path: Path) -> None:
    fake, server = _server(tmp_path, cap=100, routes=_transfer_decode(10, TREASURY))
    _call_ok(server, ARGS)
    assert not (tmp_path / "broadcast_daily_localnet.json").exists()


# --- the startup check owns the daily state file -----------------------------------


def _preflight_config(tmp_path: Path, **kw: Any) -> Config:
    base: dict[str, Any] = dict(network="localnet", state_dir=tmp_path, broadcast=True)
    base.update(kw)
    return make_config(**base)


def test_preflight_creates_a_missing_daily_state(tmp_path: Path) -> None:
    fake = FakeClient(chain_info={"chain_type": 2})
    asyncio.run(
        preflight(_preflight_config(tmp_path, daily_cap=100), client_factory=lambda c: fake)
    )
    state = json.loads((tmp_path / "broadcast_daily_localnet.json").read_text())
    assert state == {"date": today_utc(), "total": 0}


def test_preflight_refuses_a_corrupt_daily_state(tmp_path: Path) -> None:
    (tmp_path / "broadcast_daily_localnet.json").write_text("garbage")
    fake = FakeClient(chain_info={"chain_type": 2})
    with pytest.raises(StartupError, match="corrupt"):
        asyncio.run(
            preflight(_preflight_config(tmp_path, daily_cap=100), client_factory=lambda c: fake)
        )


def test_preflight_without_daily_cap_touches_nothing(tmp_path: Path) -> None:
    fake = FakeClient(chain_info={"chain_type": 2})
    asyncio.run(preflight(_preflight_config(tmp_path, cap=100), client_factory=lambda c: fake))
    assert list(tmp_path.iterdir()) == []


# --- the persistent audit file ------------------------------------------------------


def _audit_text(state_dir: Path) -> str:
    path = audit_log_path(str(state_dir))
    return path.read_text() if path.exists() else ""


def test_audit_file_line_for_allowed_send(tmp_path: Path) -> None:
    fake, server = _server(tmp_path, cap=100, routes=_transfer_decode(10, TREASURY))
    _call_ok(server, ARGS)
    text = _audit_text(tmp_path)
    assert f"outcome=allowed txid={_TXID_33} network=localnet reason=spend 10 nanopac" in text
    # the payload never reaches the file
    assert _RAW_31 not in text


def test_audit_file_lines_for_every_refusal(tmp_path: Path) -> None:
    cases: list[tuple[dict[str, Any], str, str]] = [
        (
            dict(cap=100, routes=_transfer_decode(200, TREASURY)),
            "Spending cap",
            "refused:over-cap",
        ),
        (
            dict(cap=100, allow=frozenset({ADDR_ED25519}), routes=_transfer_decode(10, TREASURY)),
            "Destination allowlist",
            "refused:allowlist",
        ),
        (
            dict(cap=100, daily_cap=100, routes=_transfer_decode(10, TREASURY)),
            "missing",
            "refused:daily-state",
        ),
        (
            dict(
                cap=100,
                routes={
                    M_DECODE: {
                        "transaction": _wire_tx(
                            3, "Sortition", {"address": ADDR_ED25519, "proof": "aa"}
                        )
                    }
                },
            ),
            "not a send the guards can measure",
            "refused:unsupported",
        ),
        (dict(cap=100, routes={}), "did not return a transaction", "refused:decode"),
    ]
    for kw, match, _outcome in cases:
        _, server = _server(tmp_path, **kw)
        _refuse(server, ARGS, match)
    text = _audit_text(tmp_path)
    for _kw, _match, outcome in cases:
        assert f"outcome={outcome}" in text


def test_audit_file_no_payload_or_node_text(tmp_path: Path) -> None:
    decode = _transfer_decode(10, TREASURY)
    _, server = _server(tmp_path, cap=100, routes=decode)
    _call_ok(server, ARGS)
    _, over = _server(tmp_path, cap=1, routes=_transfer_decode(10, TREASURY))
    _refuse(over, ARGS, "Spending cap")
    text = _audit_text(tmp_path)
    assert _RAW_31 not in text  # the payload never reaches the file
    assert "reason=spend 10 exceeds cap 1" in text  # reasons carry numbers only
    for line in text.splitlines():
        assert "outcome=" in line and "txid=" in line and "network=" in line and "reason=" in line


def test_audit_file_write_failure_warns_and_sends_go_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # State dir under a file: makedirs fails. The stderr audit stays
    # authoritative; the send must not crash.
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    state_dir = blocker / "impossible"
    with caplog.at_level(logging.WARNING, logger="pactus_chain_mcp.server"):
        fake, server = _server(state_dir, cap=100, routes=_transfer_decode(10, TREASURY))
        _call_ok(server, ARGS)
    assert fake.calls == [M_DECODE, M_BROADCAST]
    assert any("could not append" in r.getMessage() for r in caplog.records)


def test_daily_state_path_is_per_network(tmp_path: Path) -> None:
    assert daily_state_path(str(tmp_path), "mainnet") == tmp_path / "broadcast_daily_mainnet.json"
    assert daily_state_path(str(tmp_path), "testnet") == tmp_path / "broadcast_daily_testnet.json"


# --- the cross-process lock on the daily state ---------------------------------


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the non-blocking flock contender is POSIX; the cross-process"
    " serialization itself is proven by the lost-updates test on every platform",
)
def test_daily_lock_is_exclusive(tmp_path: Path) -> None:
    import fcntl

    lock_path = daily_lock_path(str(tmp_path), "localnet")
    holder = acquire_daily_lock(lock_path)
    contender = lock_path.open("a", encoding="utf-8")
    try:
        with pytest.raises(BlockingIOError):
            fcntl.flock(contender.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        release_daily_lock(holder)
        fcntl.flock(contender.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        contender.close()


def test_broadcast_refused_when_the_daily_lock_cannot_be_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The lock guards the daily cap's shared state: if it cannot be taken,
    # the send is refused before the node's broadcast call (fail closed)
    # and the refusal is audited.
    def _no_lock(path: Path) -> Any:
        raise OSError("the lock is unavailable")

    monkeypatch.setattr("pactus_chain_mcp.server.acquire_daily_lock", _no_lock)
    fake, server = _server(tmp_path, cap=100, daily_cap=100, routes=_transfer_decode(10, TREASURY))
    _refuse(server, ARGS, "could not be locked")
    assert M_BROADCAST not in fake.calls
    assert "outcome=refused:daily-state" in _audit_text(tmp_path)


def test_server_imports_with_fcntl_unavailable() -> None:
    # Windows has no fcntl: the server must still import, even read-only.
    # The SDK guards its own fcntl import by platform, so import it first,
    # then make fcntl unavailable and freshly import our modules.
    code = (
        "import sys\n"
        "from mcp.server import stdio\n"
        'sys.modules["fcntl"] = None\n'
        "import pactus_chain_mcp.server\n"
        "from pactus_chain_mcp import broadcast_state\n"
        "assert broadcast_state.today_utc()\n"
        'print("imported with fcntl unavailable")\n'
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "imported with fcntl unavailable" in proc.stdout


def _locked_increment(args: tuple[str, str, int]) -> None:
    """Child process: N read-sleep-write increments under the lock. The sleep
    is the network call between the check and the update — the exact window a
    lockless version loses."""
    state_dir, network, rounds = args
    lock_path = daily_lock_path(state_dir, network)
    state_path = daily_state_path(state_dir, network)
    for _ in range(rounds):
        handle = acquire_daily_lock(lock_path)
        try:
            date, total = load_daily_state(state_path)
            time.sleep(0.02)
            save_daily_state(state_path, date, total + 1)
        finally:
            release_daily_lock(handle)


def test_daily_lock_prevents_lost_updates(tmp_path: Path) -> None:
    ensure_daily_state(daily_state_path(str(tmp_path), "localnet"))
    context = multiprocessing.get_context("spawn")
    procs = [
        context.Process(target=_locked_increment, args=((str(tmp_path), "localnet", 5),))
        for _ in range(2)
    ]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=30)
    assert all(proc.exitcode == 0 for proc in procs), [p.exitcode for p in procs]
    _, total = load_daily_state(daily_state_path(str(tmp_path), "localnet"))
    assert total == 10
