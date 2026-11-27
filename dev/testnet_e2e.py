"""Live end-to-end run of the broadcast spend guards against the public
testnet.

Proves, with real coins and a real node, the whole guard matrix: over-cap
refusal, off-allowlist refusal, an at-cap send that commits with exact
balance arithmetic, daily-cap refusal, daily-cap still enforced after a
server restart, and the persistent audit file. Each session is a fresh
server process: the broadcaster's own 60 s gate is per process. The server
subprocess gets a minimal environment — no proxy, no inherited PACTUS_*,
and no wallet seed; the server never holds a key, the signing happens here.

Usage:
    uv run python dev/testnet_e2e.py

Needs .env at the repo root with:
    PACTUS_TESTNET_SEED=<hex>       throwaway testnet wallet (sender)
    PACTUS_TESTNET_SEED_2=<hex>     throwaway testnet wallet (receiver)
The sender must hold at least 1.1 tPAC (test coins; requesting the faucet
is an operator action). Seeds are read in-process and never printed.
Evidence goes to stdout: tx id, explorer link, balances, refusal strings,
audit lines.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

from mcp_stdio import TIMEOUT_S, LineReader, send, wait_for
from probe import ADDR_ED25519, address_from_pubkey, ed25519_public, ed25519_sign

REPO = Path(__file__).resolve().parent.parent
URL = "https://testnet1.pactus.org/jsonrpc"  # port 8545 on that host is mainnet
EXPLORER = "https://phoenix.pactusscan.com/transaction/"
NANOPAC_PER_PAC = 1_000_000_000
VALUE_NANO = 1_000_000_000  # 1.0 tPAC transfer value
FEE_NANO = 10_000_000  # 0.01 tPAC, above the estimated fee
CAP_NANO = 1_010_000_000  # per-tx cap: exactly value + fee
DAILY_NANO = 1_010_000_000  # the at-cap send consumes the whole daily budget
STATE_DIR = REPO / "local" / "testnet-e2e"
AUDIT_FILE = STATE_DIR / "broadcast_audit.log"


def _seed(name: str) -> bytes:
    """One throwaway wallet seed from .env, never printed."""
    env_file = REPO / ".env"
    if not env_file.exists():
        sys.exit(f".env not found at {env_file}: {name} is required (throwaway testnet wallet)")
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            try:
                seed = bytes.fromhex(value)
            except ValueError:
                sys.exit(f"{name} in .env is not hex")
            if len(seed) not in (16, 32):
                sys.exit(f"{name} in .env must be a 16- or 32-byte hex ed25519 seed")
            return seed
    sys.exit(f"{name} not found in .env (throwaway testnet wallet)")


def address_of(seed: bytes) -> str:
    return address_from_pubkey(ed25519_public(seed), ADDR_ED25519, "tpc")


def sign_tx(seed: bytes, unsigned_hex: str) -> str:
    """The v1.17.0 wire framing: a flags byte (flagNotSigned cleared), the
    SignBytes, the 64-byte ed25519 signature over the SignBytes, and the
    32-byte public key. The tx id (hash of the bytes after the flags) is
    unchanged by signing."""
    raw = bytes.fromhex(unsigned_hex)
    sig = ed25519_sign(seed, raw[1:])
    flags = raw[0] & 0xFD
    return f"{flags:02x}" + unsigned_hex[2:] + sig.hex() + ed25519_public(seed).hex()


def server_env(sender: str, receiver: str) -> dict[str, str]:
    return {
        "PACTUS_JSONRPC_URL": URL,
        "PACTUS_NETWORK": "testnet",
        "PACTUS_ENABLE_BROADCAST": "1",
        "PACTUS_BROADCAST_MAX_NANOPAC": str(CAP_NANO),
        "PACTUS_BROADCAST_DAILY_MAX_NANOPAC": str(DAILY_NANO),
        "PACTUS_BROADCAST_ALLOW_ADDRESSES": f"{sender},{receiver}",
        "PACTUS_BROADCAST_STATE_DIR": str(STATE_DIR),
    }


class Session:
    def __init__(self, env: dict[str, str], tag: str) -> None:
        self.tag = tag
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "pactus_chain_mcp"],
            cwd=REPO,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.stdout = LineReader(self.proc.stdout)
        self.stderr = LineReader(self.proc.stderr)
        self.next_id = 0
        try:
            self._handshake()
        except Exception as exc:  # the startup self-check may have refused
            assert self.proc.stderr is not None
            tail = "".join(
                line.decode(errors="replace") for line in self.proc.stderr.readlines()[-5:]
            )
            self.proc.wait(timeout=10)
            sys.exit(f"server {tag} failed to start ({exc}):\n{tail}")

    def _handshake(self) -> None:
        self._send(
            {
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "testnet-e2e", "version": "0.1.0"},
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

    def _wait(self, timeout: float = TIMEOUT_S) -> dict[str, Any]:
        return wait_for(self.stdout, self.next_id, timeout)

    def _call(
        self, tool: str, arguments: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        self._send({"method": "tools/call", "params": {"name": tool, "arguments": arguments or {}}})
        result = self._wait()["result"]
        if result.get("isError"):
            return None, str(result["content"][0]["text"])
        return cast("dict[str, Any]", json.loads(result["content"][0]["text"])), ""

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        payload, text = self._call(tool, arguments)
        assert payload is not None, (tool, text)
        return payload

    def call_refusal(self, tool: str, arguments: dict[str, Any] | None = None) -> str:
        payload, text = self._call(tool, arguments)
        assert payload is None, (tool, payload)
        return text

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait(timeout=10)


def balance(session: Session, address: str) -> int:
    return int(session.call("get_account", {"address": address})["balance_nanopac"])


def poll_committed(session: Session, txid: str, deadline_s: float = 300.0) -> dict[str, Any]:
    """Poll until the transaction commits; a read rate-limit refusal is the
    limit's own retry hint, so follow it (that is what any AI client does)."""
    end = time.monotonic() + deadline_s
    while True:
        out, text = session._call("get_transaction", {"id": txid, "verbosity": 1})
        if out is None:
            wait = re.search(r"retry in (\d+) seconds", text)
            if wait is not None:
                print(f"  (read limit: retrying in {wait.group(1)} s)")
                time.sleep(float(wait.group(1)) + 1.0)
            elif "not found" in text:
                # the node answers "not found" until the tx is in a block
                pass
            else:
                sys.exit(f"unexpected refusal while polling: {text}")
        elif out.get("confirmed"):
            return out
        if time.monotonic() > end:
            sys.exit(f"tx {txid} not committed within {deadline_s:.0f} s")
        time.sleep(5.0)


def expect_refusal(session: Session, raw_transaction: str, expected: str, label: str) -> None:
    err = session.call_refusal(
        "broadcast_transaction", {"raw_transaction": raw_transaction, "confirm": True}
    )
    assert err == expected, f"{label}: refusal mismatch\n got: {err}\nwant: {expected}"
    print(f"{label}\n  {err}\n")


def main() -> None:
    sender_seed = _seed("PACTUS_TESTNET_SEED")
    receiver_seed = _seed("PACTUS_TESTNET_SEED_2")
    sender = address_of(sender_seed)
    receiver = address_of(receiver_seed)
    stray = address_of(os.urandom(32))  # off-allowlist destination; fresh key, never used

    if AUDIT_FILE.exists():
        sys.exit(
            f"{AUDIT_FILE} exists from an earlier run; move it aside first (append-only audit)"
        )

    env = server_env(sender, receiver)
    print(f"node      : {URL} (testnet RPC; 8545 on that host is mainnet, not used)")
    print(f"sender    : {sender}")
    print(f"receiver  : {receiver}")
    print(f"caps      : {CAP_NANO} nanopac per tx, {DAILY_NANO} per UTC day (file-backed)")
    print("allowlist : sender + receiver only")
    print(f"state dir : {STATE_DIR}\n")

    # --- session 0: funds check ---
    s = Session(env, "funds")
    b_sender0 = balance(s, sender)
    b_receiver0 = balance(s, receiver)
    print(f"balances  : sender {b_sender0} nanopac, receiver {b_receiver0} nanopac")
    if b_sender0 < CAP_NANO + NANOPAC_PER_PAC // 10:
        s.close()
        sys.exit(
            "sender holds under 1.1 tPAC: request test coins from the faucet (operator action)"
        )
    s.close()
    print()

    # --- session A: over cap is refused, nothing sent ---
    s = Session(env, "over-cap")
    out = s.call(
        "build_transfer",
        {"sender": sender, "receiver": receiver, "amount": VALUE_NANO * 2, "fee": FEE_NANO},
    )
    expect_refusal(
        s,
        sign_tx(sender_seed, out["raw_transaction"]),
        "Error executing tool broadcast_transaction: Spending cap: this transaction costs "
        f"{VALUE_NANO * 2 + FEE_NANO} nanopac (outputs plus fee); the cap is {CAP_NANO} nanopac. "
        "To spend more, raise PACTUS_BROADCAST_MAX_NANOPAC and restart.",
        "A over-cap   : refused, nothing sent",
    )
    assert balance(s, sender) == b_sender0
    s.close()

    # --- session B: off-allowlist destination is refused, nothing sent ---
    s = Session(env, "allowlist")
    out = s.call(
        "build_transfer",
        {"sender": sender, "receiver": stray, "amount": VALUE_NANO, "fee": FEE_NANO},
    )
    expect_refusal(
        s,
        sign_tx(sender_seed, out["raw_transaction"]),
        f"Error executing tool broadcast_transaction: Destination allowlist: {stray} is not in "
        "PACTUS_BROADCAST_ALLOW_ADDRESSES. Add the address and restart, or sign and send this "
        "transaction without this server.",
        "B allowlist  : refused, nothing sent",
    )
    assert balance(s, sender) == b_sender0
    s.close()

    # --- session C: at-cap send to the allowlisted receiver commits ---
    s = Session(env, "at-cap")
    out = s.call(
        "build_transfer",
        {
            "sender": sender,
            "receiver": receiver,
            "amount": VALUE_NANO,
            "fee": FEE_NANO,
            "memo": "guards e2e",
        },
    )
    signed = sign_tx(sender_seed, out["raw_transaction"])
    assert s.call("check_transaction", {"raw_transaction": signed})["is_valid"] is True
    result = s.call("broadcast_transaction", {"raw_transaction": signed, "confirm": True})
    assert result == {"id": out["id"], "network": "testnet"}, result
    txid = cast("str", result["id"])
    print(f"C at-cap    : committed tx {txid}")
    print(f"  result    : {json.dumps(result)}")
    print(f"  explorer  : {EXPLORER}{txid}")
    print()
    poll_committed(s, txid)
    b_sender1 = balance(s, sender)
    b_receiver1 = balance(s, receiver)
    assert b_sender1 == b_sender0 - CAP_NANO, (b_sender0, b_sender1, CAP_NANO)
    assert b_receiver1 == b_receiver0 + VALUE_NANO, (b_receiver0, b_receiver1, VALUE_NANO)
    print(
        f"  balances  : sender {b_sender0} -> {b_sender1}, receiver {b_receiver0} -> {b_receiver1}"
    )
    print("  (exact arithmetic, no rounding)\n")
    s.close()

    # --- session D: the daily cap now refuses (fresh process, same day) ---
    s = Session(env, "daily")
    out = s.call(
        "build_transfer",
        {"sender": sender, "receiver": receiver, "amount": VALUE_NANO, "fee": FEE_NANO},
    )
    expect_refusal(
        s,
        sign_tx(sender_seed, out["raw_transaction"]),
        f"Error executing tool broadcast_transaction: Daily spending cap: {DAILY_NANO} nanopac "
        f"already spent today; this transaction adds {CAP_NANO} of the {DAILY_NANO} nanopac daily "
        "cap. The total resets at UTC midnight.",
        "D daily cap  : refused (the at-cap send used the whole daily budget)",
    )
    s.close()

    # --- session E: yet another restart; the file-backed daily cap survives ---
    s = Session(env, "restart")
    out = s.call(
        "build_transfer",
        {"sender": sender, "receiver": receiver, "amount": VALUE_NANO, "fee": FEE_NANO},
    )
    expect_refusal(
        s,
        sign_tx(sender_seed, out["raw_transaction"]),
        f"Error executing tool broadcast_transaction: Daily spending cap: {DAILY_NANO} nanopac "
        f"already spent today; this transaction adds {CAP_NANO} of the {DAILY_NANO} nanopac daily "
        "cap. The total resets at UTC midnight.",
        "E restart    : refused again — the daily state survived the process restart",
    )
    s.close()

    # --- the persistent audit file: one line per attempt, no payload ---
    assert AUDIT_FILE.exists()
    lines = AUDIT_FILE.read_text(encoding="utf-8").splitlines()
    print(f"audit file  : {AUDIT_FILE}")
    for line in lines:
        print(f"  {line}")
    outcomes: list[str] = []
    for line in lines:
        match = re.search(r" outcome=(\S+)", line)
        assert match is not None, line
        outcomes.append(match.group(1))
    assert outcomes == [
        "refused:over-cap",
        "refused:allowlist",
        "allowed",
        "refused:daily-cap",
        "refused:daily-cap",
    ], lines
    assert f"txid={txid}" in lines[2], lines
    assert all("raw_transaction" not in line for line in lines)
    print("\nall five guard outcomes proven live on testnet; audit matches, no payload leaked")


if __name__ == "__main__":
    main()
