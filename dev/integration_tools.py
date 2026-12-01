"""Integration pass: every one of the 25 tools, live.

Spawns the MCP server against a running node and calls each tool with
live-fitting arguments, asserting the shaping contract on every answer:
byte cap, amount pairs, untrusted wraps, honest cap markers, and the
fail-closed error paths. Needs a real node (the mock covers only the
smoke subset). Usage:

  python dev/integration_tools.py --url http://127.0.0.1:8545 --network localnet

Exits 0 with one OK line per tool, non-zero on the first contract break.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from mcp_stdio import TIMEOUT_S, LineReader, send, spawn_server, wait_for

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = PROJECT_ROOT / "dev" / "fixtures"
BYTE_CAP = 64 * 1024

# The registry order; mirrors TOOL_REGISTRY_ORDER in tests/unit/test_server.py.
TOOL_REGISTRY_ORDER = (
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
    "build_transfer",
    "build_bond",
    "build_unbond",
    "build_withdraw",
    "build_batch_transfer",
    "broadcast_transaction",
)

# Fixture-33 raw tx (unsigned probe). Decoding is pure, so decode_raw
# works on any node; check_transaction needs the sender account, which a
# fresh localnet may not have.
PROBE_TX_HEX = (
    "02018b01000080ade204197061637475732d6d63702d70726f62652d756e7369676e6564"
    "01036a166009ad0d0ec216a7d3a7bfac1ea8bcc1b6b40396a882c41ef85a07c75a6416a5"
    "7fcce95aad4a3f8094ebdc03"
)


class Session:
    def __init__(self, url: str, network: str) -> None:
        self.proc = spawn_server(url, network)
        self.stdout = LineReader(self.proc.stdout)
        self.stderr = LineReader(self.proc.stderr)
        self.next_id = 0
        self.initialize()

    def initialize(self) -> None:
        self._send(
            {
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "integration-tools", "version": "0.1.0"},
                },
            }
        )
        init = self._wait()
        assert init["result"]["serverInfo"]["name"] == "pactus-chain", init
        send(self.proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, message: dict[str, Any]) -> None:
        self.next_id += 1
        message["jsonrpc"] = "2.0"
        message["id"] = self.next_id
        send(self.proc, message)

    def _wait(self) -> dict[str, Any]:
        return wait_for(self.stdout, self.next_id, TIMEOUT_S)

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        self._send(
            {
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments or {}},
            }
        )
        call = self._wait()
        result = call["result"]
        assert not result.get("isError"), (tool, result)
        payload = cast(dict[str, Any], json.loads(result["content"][0]["text"]))
        # the engine caps the compact serialization; the wire text is
        # pretty-printed, so assert on the parsed result
        assert len(json.dumps(payload, separators=(",", ":"))) <= BYTE_CAP, (
            tool,
            "over the byte cap",
        )
        return payload

    def call_error(self, tool: str, arguments: dict[str, Any]) -> str:
        self._send(
            {
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
        )
        call = self._wait()
        result = call["result"]
        assert result.get("isError"), (tool, "expected an error", result)
        return cast(str, result["content"][0]["text"])

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait(timeout=10)


def fixture(name: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((FIXTURES / name).read_text()))


def ok(
    session: Session,
    tool: str,
    arguments: dict[str, Any] | None,
    check: Callable[[dict[str, Any]], None],
) -> None:
    payload = session.call(tool, arguments)
    check(payload)
    print(f"OK: {tool} -> {json.dumps(payload)[:110]}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--network", default="localnet")
    args = parser.parse_args()

    session = Session(args.url, args.network)
    try:
        # 0. the registry: exactly the 25 tools, table order
        session._send({"method": "tools/list"})
        tools = session._wait()["result"]["tools"]
        names = [t["name"] for t in tools]
        assert names == list(TOOL_REGISTRY_ORDER), names
        print(f"OK: tools/list -> {len(names)} tools in table order")

        # 1. get_chain_info — anchor for the rest of the run
        def check_chain(p: dict[str, Any]) -> None:
            assert p["last_block_height"] > 0
            assert len(p["last_block_hash"]) == 64
            assert p["total_power_nanopac"] == str(int(p["total_power_nanopac"]))

        ok(session, "get_chain_info", None, check_chain)
        last_height = session.call("get_chain_info")["last_block_height"]

        # 2. get_block v1 (genesis: the bootstrap transfer)
        def check_block_v1(p: dict[str, Any]) -> None:
            assert p["height"] == 1
            assert p["block_time_iso"].startswith("20")
            assert isinstance(p["txs"], list) and p["txs"]
            assert p["txs_total"] == len(p["txs"])
            for tx in p["txs"]:  # v1 txs: id + raw data only
                assert set(tx) == {"id", "data"}, tx

        ok(session, "get_block", {"height": 1, "verbosity": 1}, check_block_v1)

        # 3. get_block v2 (height 2: the decoded bootstrap batch transfer)
        def check_block_v2(p: dict[str, Any]) -> None:
            assert p["height"] == 2
            tx = p["txs"][0]
            assert tx["value_nanopac"] == str(int(tx["value_nanopac"]))
            assert tx["payload_type"] == 6
            assert tx["payload"]["sender"] == "0" * 42
            assert "Payload" not in tx
            assert tx["confirmed"] is True

        ok(session, "get_block", {"height": 2, "verbosity": 2}, check_block_v2)
        txid = session.call("get_block", {"height": 2, "verbosity": 2})["txs"][0]["id"]
        txs2 = session.call("get_block", {"height": 2, "verbosity": 2})["txs"]
        sender = txs2[0]["payload"]["recipients"][0]["receiver"]
        sender2 = txs2[0]["payload"]["recipients"][1]["receiver"]

        # 4. get_block v0 (latest: raw data only, no txs)
        def check_block_v0(p: dict[str, Any]) -> None:
            assert p["height"] == last_height
            assert "txs" not in p
            assert len(p["data"]) > 0

        ok(session, "get_block", {"height": last_height, "verbosity": 0}, check_block_v0)

        # 5. get_block_hash / get_block_height round-trip
        hash1 = session.call("get_block_hash", {"height": 1})["hash"]
        assert len(hash1) == 64

        def check_height(p: dict[str, Any]) -> None:
            assert p["height"] == 1

        ok(session, "get_block_height", {"hash": hash1}, check_height)

        # 6. get_account — treasury (no number) and a real account
        def check_treasury(p: dict[str, Any]) -> None:
            assert p["number"] == 0
            assert int(p["balance_nanopac"]) > 0

        ok(session, "get_account", {"address": "0" * 42}, check_treasury)

        def check_account(p: dict[str, Any]) -> None:
            assert p["number"] >= 1
            assert p["address"] == sender

        ok(session, "get_account", {"address": sender}, check_account)

        # 7. get_validator_by_number (0 = the bootstrap validator) + get_validator
        val0 = session.call("get_validator_by_number", {"number": 0})
        assert val0["number"] == 0
        assert val0["stake_nanopac"] == str(int(val0["stake_nanopac"]))

        def check_validator(p: dict[str, Any]) -> None:
            assert p["hash"] == val0["hash"]
            assert p["public_key"].startswith(("public", "tpublic"))

        ok(session, "get_validator", {"address": val0["address"]}, check_validator)

        # 8. get_public_key — a bootstrap recipient on a fresh localnet has
        # never signed, so no key is registered: both outcomes are valid,
        # the wiring and the clean error path are what we exercise
        try:
            p = session.call("get_public_key", {"address": sender})
            assert p["public_key"].startswith(("public", "tpublic"))
            print(f"OK: get_public_key -> {p['public_key'][:20]}...")
        except AssertionError as exc:
            err = str(exc)
            assert "public key not found" in err, err
            print("OK: get_public_key -> no registered key, clean NotFound")

        # 9. get_committee_info
        def check_committee(p: dict[str, Any]) -> None:
            assert p["committee_size"] >= 1
            assert p["validators_total"] == len(p["validators"]) <= 500
            assert p["total_power_nanopac"] == str(int(p["total_power_nanopac"]))
            assert isinstance(p["protocol_versions"], dict)

        ok(session, "get_committee_info", None, check_committee)

        # 10. get_transaction v1 (the block-2 tx) and the v2 quirk
        def check_tx(p: dict[str, Any]) -> None:
            assert p["id"] == txid
            assert p["block_height"] == 2
            assert p["confirmed"] is True
            assert p["confirmations"] >= 0
            assert p["payload_type"] == 6

        ok(session, "get_transaction", {"id": txid, "verbosity": 1}, check_tx)

        def check_tx_v2(p: dict[str, Any]) -> None:
            assert set(p) <= {"block_height", "block_time", "block_time_iso"}
            assert p["block_height"] == 2

        ok(session, "get_transaction", {"id": txid, "verbosity": 2}, check_tx_v2)

        # 11. get_mempool (likely empty on localnet: the contract still holds)
        def check_mempool(p: dict[str, Any]) -> None:
            assert isinstance(p["txs"], list)
            assert p["txs_total"] == len(p["txs"])

        ok(session, "get_mempool", {}, check_mempool)

        # 12. estimate_fee
        def check_fee(p: dict[str, Any]) -> None:
            assert p["amount_nanopac"] == str(int(p["amount_nanopac"]))
            assert p["fee_nanopac"] == str(int(p["fee_nanopac"]))
            assert int(p["fee_nanopac"]) > 0

        ok(session, "estimate_fee", {"amount": 1_000_000_000, "payload_type": 1}, check_fee)

        # 13. check_transaction (probe tx). Valid where its sender account
        # exists; a fresh localnet may lack it, in which case a clean node
        # error is the expected outcome. Both exercise the live wiring.
        try:
            p = session.call("check_transaction", {"raw_transaction": PROBE_TX_HEX})
            assert p["is_valid"] is True
            print("OK: check_transaction -> is_valid true")
        except AssertionError as exc:
            err = str(exc)
            assert "no account found" in err or "not found" in err.lower(), err
            print("OK: check_transaction -> clean node error (sender absent)")

        # 14-16. network group
        def check_node(p: dict[str, Any]) -> None:
            assert p["moniker"] == {"untrusted_text": str(p["moniker"]["untrusted_text"])}
            assert p["started_at_iso"].startswith("20")

        ok(session, "get_node_info", None, check_node)

        def check_network(p: dict[str, Any]) -> None:
            assert isinstance(p["network_name"], str)
            assert p["connected_peers_count"] >= 0

        ok(session, "get_network_info", None, check_network)

        def check_peers(p: dict[str, Any]) -> None:
            assert isinstance(p["peers"], list)
            assert p["peers_total"] == len(p["peers"])

        ok(session, "list_peers", {}, check_peers)

        # 17. verify_message (a signed-message triple: valid on any node)
        params40 = fixture("40-verify_message-valid.json")["request"]["params"]

        def check_verify(p: dict[str, Any]) -> None:
            assert p["is_valid"] is True

        ok(session, "verify_message", params40, check_verify)

        # 18. decode_raw_transaction (the unsigned probe transfer)
        def check_decode(p: dict[str, Any]) -> None:
            assert p["value_nanopac"] == "1000000000"
            assert p["payload_type"] == 1
            assert p["memo"] == {"untrusted_text": "pactus-mcp-probe-unsigned"}
            assert p["confirmed"] is False
            assert "block_height" not in p

        ok(session, "decode_raw_transaction", {"raw_transaction": PROBE_TX_HEX}, check_decode)

        # 18b. decode_address (a localnet account: purely local, no node call)
        def check_decode_address(p: dict[str, Any]) -> None:
            assert p["address"] == sender
            assert p["valid"] is True
            assert p["address_network"] == "testnet or localnet"
            assert p["matches_configured_network"] is True

        ok(session, "decode_address", {"address": sender}, check_decode_address)

        # 19. build_transfer — unsigned: the node's own decode matches the params
        p = session.call(
            "build_transfer",
            {"sender": sender, "receiver": sender2, "amount": 1, "fee": 0, "memo": "dev-build"},
        )
        assert p["id"] == p["decoded"]["id"]
        assert p["decoded"]["payload"]["sender"] == sender
        assert p["decoded"]["payload"]["receiver"] == sender2
        assert p["decoded"]["payload"]["amount_nanopac"] == "1"
        assert p["decoded"]["memo"] == {"untrusted_text": "dev-build"}
        assert p["decoded"]["lock_time"] > 0  # lock_time 0 materializes to a height
        raw_unsigned = p["raw_transaction"]
        print(f"OK: build_transfer -> {p['id'][:16]}... decoded matches params")

        # 20. build_bond (receiver = the bootstrap validator)
        p = session.call(
            "build_bond",
            {"sender": sender, "receiver": val0["address"], "stake": 1_000_000_000},
        )
        assert p["id"] == p["decoded"]["id"]
        assert p["decoded"]["payload"]["receiver"] == val0["address"]
        assert p["decoded"]["payload"]["stake_nanopac"] == "1000000000"
        print("OK: build_bond -> decoded matches params")

        # 21. build_unbond (free tx: no fee on the wire)
        p = session.call(
            "build_unbond", {"validator_address": val0["address"], "memo": "dev-unbond"}
        )
        assert p["id"] == p["decoded"]["id"]
        assert p["decoded"]["payload"]["validator"] == val0["address"]
        assert p["decoded"]["memo"] == {"untrusted_text": "dev-unbond"}
        print("OK: build_unbond -> decoded matches params")

        # 22. build_withdraw (validator -> account)
        p = session.call(
            "build_withdraw",
            {"validator_address": val0["address"], "account_address": sender2, "amount": 1},
        )
        assert p["id"] == p["decoded"]["id"]
        assert p["decoded"]["payload"]["validator_address"] == val0["address"]
        assert p["decoded"]["payload"]["account_address"] == sender2
        assert p["decoded"]["payload"]["amount_nanopac"] == "1"
        print("OK: build_withdraw -> decoded matches params")

        # 23. build_batch_transfer (2 distinct account recipients)
        p = session.call(
            "build_batch_transfer",
            {
                "sender": sender,
                "recipients": [
                    {"receiver": sender2, "amount": 1},
                    {"receiver": sender, "amount": 1},
                ],
            },
        )
        assert p["id"] == p["decoded"]["id"]
        assert p["decoded"]["payload"]["recipients"] == [
            {"receiver": sender2, "amount_nanopac": "1", "amount_pac": 1 / 1e9},
            {"receiver": sender, "amount_nanopac": "1", "amount_pac": 1 / 1e9},
        ]
        print("OK: build_batch_transfer -> decoded matches params")

        # 24. broadcast_transaction — the env gate: this probe spawns the server
        # without PACTUS_ENABLE_BROADCAST, so the refusal IS the contract
        err = session.call_error(
            "broadcast_transaction",
            {"raw_transaction": raw_unsigned, "confirm": True},
        )
        assert "PACTUS_ENABLE_BROADCAST=1" in err, err
        print("OK: broadcast_transaction -> refused without the env gate")

        # fail-closed paths, live
        err = session.call_error("get_block", {"height": last_height + 10_000})
        assert "above the current chain height" in err, err
        print("OK: get_block above chain height -> refused before the node")

        err = session.call_error("get_transaction", {"id": "ab" * 32})
        assert "not found" in err.lower(), err
        print("OK: get_transaction unknown id -> node NotFound surfaced")

        known_validator_addr = fixture("22-get_validator.json")["request"]["params"]["address"]
        err = session.call_error("get_validator", {"address": known_validator_addr})
        assert "not found" in err.lower(), err
        print("OK: get_validator absent validator -> node NotFound surfaced")

        print("INTEGRATION: all 25 tools pass against the live node")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
