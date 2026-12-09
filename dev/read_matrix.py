"""Live read matrix: drive the readonly entry against a real public node and
call all the reading tools with inputs derived from live chain data.

Reads only: no builders, no broadcast, no PACTUS_ENABLE_BROADCAST. The
harness pins PACTUS_READ_CALLS_PER_MINUTE=0 (the dev-harness convention,
same as spawn_server) so the rapid calls are not rate-refused.

Exits 0 when every tool answered (ok, or a refusal the harness documents
as expected) and 1 on a crash, timeout or protocol break.

Usage:
    python dev/read_matrix.py --network testnet
    python dev/read_matrix.py --network mainnet
    python dev/read_matrix.py --network mainnet --url https://host/jsonrpc
    python dev/read_matrix.py --network mainnet --with-history

--with-history keeps the third-party address-history tool (on by default)
and calls it once (it reads the PactusScan API, not the node); without it
the matrix switches the tool off with PACTUS_ENABLE_ADDRESS_HISTORY=0.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import probe
from mcp_stdio import LineReader, send, wait_for

TIMEOUT_S = 30.0
DEFAULT_URLS = {
    "testnet": "https://testnet1.pactus.org/jsonrpc",
    "mainnet": "https://bootstrap1.pactus.org/jsonrpc",
    "localnet": "http://127.0.0.1:8545",
}
# Synthetic input for the two raw-hex tools: no raw transaction is reachable
# from read-only live data (builders are excluded from the readonly entry),
# so an even-length hex the node must refuse exercises the decode path.
SYNTHETIC_RAW = "deadbeef"
# The readonly entry's registry: the reading tools, in order (kept in
# sync with tests/unit/test_server.py READONLY_TOOL_ORDER).
READONLY_TOOLS = (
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
)
HISTORY_TOOL = "get_address_history"
ROOT = Path(__file__).resolve().parent.parent


class Matrix:
    def __init__(self, url: str, network: str, history: bool = False) -> None:
        self.url = url
        self.network = network
        self.history = history
        self.results: dict[str, tuple[str, str]] = {}
        self._id = 0
        env = {k: v for k, v in os.environ.items() if not k.startswith("PACTUS_")}
        env.update(
            {
                "PACTUS_JSONRPC_URL": url,
                "PACTUS_NETWORK": network,
                "PACTUS_READ_CALLS_PER_MINUTE": "0",
            }
        )
        env["PACTUS_ENABLE_ADDRESS_HISTORY"] = "1" if history else "0"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "pactus_chain_mcp.readonly"],
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self.proc.stdout is not None and self.proc.stderr is not None
        self.stdout = LineReader(self.proc.stdout)
        self.stderr = LineReader(self.proc.stderr)

    def wait_for_startup(self) -> str:
        marker = f"serving at {self.url} ({self.network})"
        for _ in range(120):
            for line in self.stderr.take_lines(0.5):
                if line == "\x00":
                    raise TimeoutError("the server closed stderr before startup")
                if marker in line:
                    return line
        raise TimeoutError(f"no startup line naming {marker!r} within 60 s")

    def handshake(self) -> None:
        send(
            self.proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "read-matrix", "version": "0.1.0"},
                },
            },
        )
        wait_for(self.stdout, 1, TIMEOUT_S)
        send(self.proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._id = 1

    def call(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        self._id += 1
        params: dict[str, Any] = {"name": name}
        if args is not None:
            params["arguments"] = args
        send(
            self.proc, {"jsonrpc": "2.0", "id": self._id, "method": "tools/call", "params": params}
        )
        response = wait_for(self.stdout, self._id, TIMEOUT_S)
        result = response.get("result", response)
        if result.get("isError"):
            return {"isError": True, "message": result["content"][0]["text"]}
        return {"isError": False, "payload": json.loads(result["content"][0]["text"])}

    def record(self, name: str, outcome: dict[str, Any], note: str = "") -> None:
        if outcome["isError"]:
            self.results[name] = ("refused", outcome["message"])
        else:
            self.results[name] = ("ok", self._digest(name, outcome["payload"]))
        detail = self.results[name][1]
        shown = f"{detail} [{note}]" if note else detail
        print(f"  {name}: {self.results[name][0]} — {shown[:160]}")

    def _digest(self, name: str, payload: Any) -> str:
        if name == "get_chain_info":
            return self._chain_digest(payload)
        if name == "get_block":
            return f"height {payload.get('height')}, {len(payload.get('txs', []))} txs"
        if name == "get_block_hash":
            return str(payload.get("hash", ""))[:24] + "…"
        if name == "get_block_height":
            return str(payload.get("height"))
        if name == "get_account":
            number = payload.get("number")
            shape = " (zero shape — account never seen)" if number == 0 else ""
            return (
                f"account {str(payload.get('address'))[:20]}… number {number} "
                f"balance {payload.get('balance_pac')} PAC{shape}"
            )
        if name in ("get_validator", "get_validator_by_number"):
            return f"validator {str(payload.get('address'))[:20]}… number {payload.get('number')}"
        if name == "get_public_key":
            return f"key {str(payload.get('public_key'))[:20]}…"
        if name == "get_committee_info":
            return f"committee of {len(payload.get('validators', []))} validators"
        if name == "get_transaction":
            return f"tx {str(payload.get('id'))[:16]}… block {payload.get('block_height')}"
        if name == "get_mempool":
            return f"{len(payload.get('txs', []))} pending txs"
        if name == "estimate_fee":
            return f"fee {payload.get('fee_pac')} PAC for {payload.get('amount_pac')} PAC"
        if name == "check_transaction":
            return f"is_valid {payload.get('is_valid')}"
        if name == "get_node_info":
            return f"network {payload.get('network')} provenance {payload.get('provenance')}"
        if name == "get_network_info":
            return f"{payload.get('connected_peers_count')} peers connected"
        if name == "list_peers":
            return f"{len(payload.get('peers', []))} peers"
        if name == "verify_message":
            return f"is_valid {payload.get('is_valid')}"
        if name == "decode_raw_transaction":
            return f"tx {str(payload.get('id'))[:16]}… payload_type {payload.get('payload_type')}"
        if name == "decode_address":
            return (
                f"{payload.get('type')} {payload.get('kind')} on {payload.get('address_network')}"
            )
        if name == HISTORY_TOOL:
            shown, total = len(payload.get("txs", [])), payload.get("total")
            return f"{shown} of {total} txs via {payload.get('source')}"
        return json.dumps(payload)[:80]

    def _chain_digest(self, payload: dict[str, Any]) -> str:
        base = f"height {payload.get('last_block_height')}"
        if "chain_type" in payload:
            return f"{base} (chain_type {payload['chain_type']})"
        if self.network == "mainnet":
            proof = (
                type(payload.get("last_block_height")) is int
                and type(payload.get("total_validators")) is int
            )
            note = "chain proof present, self-check accepts" if proof else "chain proof MISSING"
            return f"{base} (chain_type absent — expected on mainnet, the node omits it; {note})"
        return f"{base} (chain_type absent — NOT expected on {self.network})"


def _collect_candidates(txs: list[dict[str, Any]]) -> list[str]:
    """Account-address candidates from canonical tx payloads, in order, deduped."""
    out: list[str] = []
    for tx in txs:
        payload = tx.get("payload", {})
        if not isinstance(payload, dict):
            continue
        values = [
            payload.get(k) for k in ("sender", "receiver", "delegate_owner", "account_address")
        ]
        recipients = payload.get("recipients")
        if isinstance(recipients, list):
            values += [r.get("receiver") for r in recipients if isinstance(r, dict)]
        for value in values:
            if isinstance(value, str) and value not in out:
                out.append(value)
    return out


def _first_signed(txs: list[dict[str, Any]]) -> dict[str, Any] | None:
    for tx in txs:
        if tx.get("signature") and tx.get("public_key"):
            return tx
    return None


def _first_transfer(txs: list[dict[str, Any]]) -> dict[str, Any] | None:
    for tx in txs:
        if tx.get("payload_type") == 1 and isinstance(tx.get("payload"), dict):
            return tx
    return None


def _synthetic_verify(network: str) -> dict[str, str] | None:
    """Throwaway ed25519 keypair (stdlib, self-tested in probe.py) signing a
    fixed message. The node verifies the crypto only — nothing is broadcast,
    funded, or persisted. probe.pubkey_string takes the ADDRESS HRP
    (pc/tpc) and maps it to the key HRP itself."""
    hrp = {"mainnet": "pc", "testnet": "tpc"}.get(network)
    if hrp is None:
        return None
    seed = os.urandom(32)
    message = "read matrix synthetic verify"
    return {
        "message": message,
        "signature": probe.ed25519_sign(seed, message.encode()).hex(),
        "public_key": probe.pubkey_string(probe.ed25519_public(seed), hrp),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network", required=True, choices=sorted(DEFAULT_URLS))
    parser.add_argument("--url", default=None)
    parser.add_argument("--with-history", action="store_true", help="also call get_address_history")
    parser.add_argument("--scan", type=int, default=50, help="blocks to walk back for a tx")
    args = parser.parse_args()
    url = args.url or DEFAULT_URLS[args.network]

    tool_count = len(READONLY_TOOLS) + int(args.with_history)
    print(f"read matrix: {args.network} at {url} (readonly entry, {tool_count} tools)")
    m = Matrix(url, args.network, args.with_history)
    try:
        print(f"startup: {m.wait_for_startup()}")
        m.handshake()

        chain = m.call("get_chain_info")
        height = chain["payload"]["last_block_height"]
        m.record("get_chain_info", chain)

        # Walk back from the tip to a block with txs; the chosen block's
        # response is the matrix's get_block entry (earlier blocks are setup).
        block: dict[str, Any] | None = None
        for h in range(height, max(height - args.scan, 0), -1):
            block = m.call("get_block", {"height": h})
            if block["isError"] or block["payload"].get("txs"):
                break
        assert block is not None
        block_txs = [] if block["isError"] else block["payload"].get("txs", [])
        used_height = (
            height - args.scan + 1 if block["isError"] else int(block["payload"]["height"])
        )
        m.record("get_block", block)

        tx = block_txs[0] if block_txs else {}
        full_tx: dict[str, Any] = {}
        if tx:
            got = m.call("get_transaction", {"id": tx["id"]})
            if not got["isError"]:
                full_tx = got["payload"]
            m.record("get_transaction", got)
        else:
            m.results["get_transaction"] = ("refused", "no transaction derived (setup broke)")
            print("  get_transaction: refused — no transaction derived (setup broke)")

        m.record("get_block_hash", m.call("get_block_hash", {"height": used_height}))
        m.record(
            "get_block_height",
            m.call("get_block_height", {"hash": chain["payload"]["last_block_hash"]}),
        )

        committee = m.call("get_committee_info")
        m.record("get_committee_info", committee)
        validators = [] if committee["isError"] else committee["payload"].get("validators", [])
        validator = validators[0] if validators else {}

        # The mempool is queried here (not in registry order) because its
        # signed pending txs are the live source of a signature/public_key
        # pair and of transfer candidates on a quiet chain.
        pool = m.call("get_mempool")
        m.record("get_mempool", pool)
        pool_txs = [] if pool["isError"] else pool["payload"].get("txs", [])

        # A quiet chain commits mostly system txs (treasury sender, no
        # signature). If no transfer has surfaced, walk back further for the
        # last one: its sender has an account, its signature is a live pair.
        transfer_tx = _first_transfer([full_tx, *block_txs, *pool_txs])
        if transfer_tx is None:
            for h in range(used_height - 1, max(used_height - 300, 0), -1):
                time.sleep(0.15)
                deep = m.call("get_block", {"height": h})
                if deep["isError"]:
                    continue
                transfer_tx = _first_transfer(deep["payload"].get("txs", []))
                if transfer_tx is not None:
                    break

        candidates = (
            _collect_candidates([transfer_tx] if transfer_tx else [])
            + _collect_candidates([full_tx])
            + _collect_candidates(block_txs)
            + _collect_candidates(pool_txs)
        )
        # Delegated validators' owners have account entries (the delegation
        # created them); they beat raw validator addresses, which the node
        # answers "not found" for until the validator transfers.
        for v in validators:
            owner = v.get("delegate_owner")
            if isinstance(owner, str) and owner not in candidates:
                candidates.append(owner)
        for value in (validator.get("address"),):
            if isinstance(value, str) and value not in candidates:
                candidates.append(value)
        # The bech32 prefix comes from a live validator address (network HRP +
        # '1'); the treasury is the bare zero address and must not be a
        # candidate for the account or key tools.
        vaddr = validator.get("address")
        prefix = vaddr[: vaddr.index("1") + 1] if isinstance(vaddr, str) and "1" in vaddr else ""
        if prefix:
            candidates = [c for c in candidates if c.startswith(prefix)] or candidates

        account = {"isError": True, "message": "no account candidates derived from live data"}
        for address in candidates:
            account = m.call("get_account", {"address": address})
            if not account["isError"]:
                break
        m.record("get_account", account)

        key = {"isError": True, "message": "no candidate address holds a public key"}
        for address in candidates:
            key = m.call("get_public_key", {"address": address})
            if not key["isError"]:
                break
        m.record("get_public_key", key)

        if validator:
            m.record("get_validator", m.call("get_validator", {"address": validator["address"]}))
            m.record(
                "get_validator_by_number",
                m.call("get_validator_by_number", {"number": validator.get("number", 0)}),
            )
        else:
            for name in ("get_validator", "get_validator_by_number"):
                m.results[name] = ("refused", "no committee validator derived (setup broke)")
                print(f"  {name}: refused — no committee validator derived (setup broke)")

        m.record(
            "estimate_fee", m.call("estimate_fee", {"amount": 1_000_000_000, "payload_type": 1})
        )

        note_raw = (
            "synthetic even-length hex (no raw tx is reachable from read-only live data) — "
            "the refusal exercises the node decode path; error_message is untrusted-wrapped"
        )
        m.record(
            "check_transaction",
            m.call("check_transaction", {"raw_transaction": SYNTHETIC_RAW}),
            note_raw,
        )
        m.record("get_node_info", m.call("get_node_info"))
        m.record("get_network_info", m.call("get_network_info"))
        m.record("list_peers", m.call("list_peers"))

        live = _first_signed([t for t in (transfer_tx, full_tx, *pool_txs, *block_txs) if t])
        note_sig = ""
        expect_valid = False
        if live:
            verify_args: dict[str, Any] | None = {
                "message": "read matrix probe",
                "signature": live["signature"],
                "public_key": live["public_key"],
            }
            note_sig = (
                "live tx public_key + signature with a synthetic message — the tx signature "
                "covers the tx hash, so is_valid false is expected"
            )
            expect_valid = False
        else:
            verify_args = _synthetic_verify(m.network)
            if verify_args is None:
                m.results["verify_message"] = (
                    "refused",
                    "not called: no signed tx in the window and no synthetic "
                    "key path for this network",
                )
                print("  verify_message: refused — not called (no signed tx, no key path)")
                verify_args = None
            else:
                note_sig = (
                    "no signed tx in the mempool or block window — throwaway keypair "
                    "generated locally for this run; the node verifies crypto only, "
                    "nothing is broadcast"
                )
                expect_valid = True
        if verify_args is not None:
            verify = m.call("verify_message", verify_args)
            if not verify["isError"] and verify["payload"].get("is_valid") is not expect_valid:
                note_sig += (
                    f" (UNEXPECTED: is_valid {verify['payload'].get('is_valid')!r} — inspect input)"
                )
            m.record("verify_message", verify, note_sig)

        m.record(
            "decode_raw_transaction",
            m.call("decode_raw_transaction", {"raw_transaction": SYNTHETIC_RAW}),
            note_raw,
        )

        sample = next((c for c in candidates if isinstance(c, str)), "")
        if sample:
            m.record("decode_address", m.call("decode_address", {"address": sample}))
        else:
            m.results["decode_address"] = ("refused", "no address candidate derived")
            print("  decode_address: refused — no address candidate derived")
        if args.with_history and sample:
            hist = m.call(HISTORY_TOOL, {"address": sample, "limit": 5})
            good = (
                not hist["isError"]
                and "pactusscan.com"
                in str(hist["payload"].get("source", ""))
                + str(hist["payload"].get("source_url", ""))
                and isinstance(hist["payload"].get("txs"), list)
            )
            m.record(HISTORY_TOOL, hist, "" if good else "UNEXPECTED answer shape — inspect")
        expected = [*READONLY_TOOLS, *([HISTORY_TOOL] if args.with_history else [])]

        ok = sum(1 for status, _ in m.results.values() if status == "ok")
        refused = sum(1 for status, _ in m.results.values() if status == "refused")
        other = [name for name, (status, _) in m.results.items() if status not in ("ok", "refused")]
        missing = [name for name in expected if name not in m.results]
        print()
        print(
            f"matrix: {len(m.results)}/{len(expected)} tools answered — {ok} ok, {refused} refused "
            "(expected refusals are noted above)"
        )
        if missing:
            print(f"not called: {missing}")
        if other:
            print(f"not answered (crash/timeout/protocol break): {other}")
        return 1 if (missing or other) else 0
    except (TimeoutError, AssertionError, KeyError, IndexError, json.JSONDecodeError) as exc:
        print(f"matrix FAILED: {type(exc).__name__}: {exc}")
        return 1
    finally:
        m.proc.kill()
        m.proc.wait(timeout=10)


if __name__ == "__main__":
    sys.exit(main())
