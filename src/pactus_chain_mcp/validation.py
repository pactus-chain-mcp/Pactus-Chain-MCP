"""Input validation for every tool, run before any node call.

Validators raise ToolError with the exact problem and the fix. Address
checksums use a vendored bech32m (BIP-350) check: the `bech32` PyPI package
is BIP-173 only and fails on every live Pactus address;
the algorithm here matches the probe's self-tested implementation, which was
checked against live localnet addresses.
"""

from __future__ import annotations

import string

from mcp.server.mcpserver.exceptions import ToolError

from pactus_chain_mcp.config import HRP, PUBKEY_HRP
from pactus_chain_mcp.schemas import MAX_POOL_LIMIT, MAX_TX_LIMIT

# The treasury is a 42-zero literal, not bech32m; queryable via get_account.
TREASURY_ADDRESS = "0" * 42
_ADDR_PAYLOAD_BYTES = 20
_ADDR_TYPES = {1: "validator", 2: "bls", 3: "ed25519", 4: "secp256k1"}
_PUBKEY_TYPES = {1: "BLS", 3: "ed25519", 4: "secp256k1"}
_HASH_LEN = 64
_RAW_HEX_MAX_CHARS = 16 * 1024
_VERIFY_MSG_MAX_CHARS = 1024
_VERIFY_SIG_MAX_CHARS = 1024
_HEX = set(string.hexdigits)

# Verbosity and payload_type enums (settled live against recorded node answers;
# payload types 0..7 per v1.17.0 types/tx/payload/payload.go — TypeAnchor = 7).
VERBOSITY_MIN, VERBOSITY_MAX = 0, 2
PAYLOAD_TYPE_MIN, PAYLOAD_TYPE_MAX = 0, 7

# Builder bounds, each from the v1.17.0 source:
# amount.MaxNanoPAC, uint32 wire, maxMemoLength (Go len =
# bytes), param.MaxDelegateOwnerRewardShare, payload maxBatchRecipients.
MAX_NANOPAC = 42_000_000_000_000_000
MAX_UINT32 = 4_294_967_295
MAX_MEMO_BYTES = 64
MAX_DELEGATE_SHARE = 700_000_000
_DELEGATE_SHARE_STEP = 32
MIN_BATCH_RECIPIENTS, MAX_BATCH_RECIPIENTS = 2, 8
# Address TYPE per builder field: an account is bech32m type 2-4 (BLS,
# ed25519, secp256k1) plus the 42-zero treasury literal, which IS an account;
# a validator is type 1 only.
_ACCOUNT_ADDR_TYPES = frozenset({2, 3, 4})
_VALIDATOR_ADDR_TYPE = 1

# BIP-350 bech32m
_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BIP350_CONST = 0x2BC830A3
_GEN = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)


def _polymod(values: list[int]) -> int:
    chk = 1
    for value in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ value
        for i in range(5):
            chk ^= _GEN[i] if (top >> i) & 1 else 0
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def bech32m_encode(hrp: str, data5: list[int]) -> str:
    checksum = _polymod(_hrp_expand(hrp) + data5 + [0] * 6) ^ _BIP350_CONST
    out = [hrp + "1"] + [_CHARSET[d] for d in data5]
    for i in range(5, -1, -1):
        out.append(_CHARSET[(checksum >> (5 * i)) & 31])
    return "".join(out)


def bech32m_decode(s: str) -> tuple[str, list[int]] | None:
    """(hrp, 5-bit data) if s is a valid bech32m string, else None.

    Mixed case, bad charset, wrong length or bad checksum all give None.
    """
    if not s or (s.lower() != s and s.upper() != s):
        return None
    s = s.lower()
    pos = s.rfind("1")
    if pos < 1 or pos > 83 or pos + 7 > len(s) or len(s) > 1023:
        return None
    if any(c not in _CHARSET for c in s[pos + 1 :]):
        return None
    data = [_CHARSET.index(c) for c in s[pos + 1 :]]
    if _polymod(_hrp_expand(s[:pos]) + data) != _BIP350_CONST:
        return None
    return s[:pos], data[:-6]


def _five_to_eight(data5: list[int]) -> list[int] | None:
    acc = 0
    bits = 0
    out: list[int] = []
    for value in data5:
        if value >> 5:
            return None
        acc = (acc << 5) | value
        bits += 5
        while bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    if bits >= 5 or (acc << (8 - bits)) & 0xFF:
        return None
    return out


def _address_body(data5: list[int]) -> tuple[int, list[int]]:
    """(type, 20-byte hash) of a decoded address, or ToolError naming the fault."""
    if not data5:
        raise ToolError("Invalid address: missing type group")
    type_byte = data5[0]
    payload = _five_to_eight(data5[1:])
    if payload is None or len(payload) != _ADDR_PAYLOAD_BYTES:
        got = 0 if payload is None else len(payload)
        raise ToolError(
            f"Invalid address length: expected {_ADDR_PAYLOAD_BYTES} payload bytes, got {got}"
        )
    if type_byte not in _ADDR_TYPES:
        raise ToolError(f"Unknown address type: {type_byte} (expected 1, 2, 3 or 4)")
    return type_byte, payload


def validate_address(addr: str, network: str) -> str:
    """Raises ToolError naming the problem and the fix; returns the address."""
    if not isinstance(addr, str):
        raise ToolError(f"Invalid address: expected a string, got {type(addr).__name__}")
    if addr == TREASURY_ADDRESS:
        return addr
    expected_hrp = HRP[network]
    decoded = bech32m_decode(addr)
    if decoded is None:
        raise ToolError("Invalid address checksum: not a valid bech32m string")
    hrp, data5 = decoded
    if hrp != expected_hrp:
        preview = addr if len(addr) <= 12 else addr[:12] + "..."
        raise ToolError(
            f"Wrong network prefix: got {preview}, expected {expected_hrp}1 "
            f"(PACTUS_NETWORK={network}; set PACTUS_NETWORK for other-network addresses)"
        )
    _address_body(data5)
    return addr


# Address prefix -> the network(s) that use it (localnet shares tpc).
_NETWORK_BY_HRP = {"pc": "mainnet", "tpc": "testnet or localnet"}


def describe_address(addr: object) -> dict[str, object]:
    """Decode any network's address locally: prefix, type, 20-byte hash.

    Unlike validate_address this is not a network gate: a testnet address
    decodes on a mainnet server. Raises ToolError naming the problem.
    """
    if not isinstance(addr, str):
        raise ToolError(f"Invalid address: expected a string, got {type(addr).__name__}")
    if addr == TREASURY_ADDRESS:
        return {
            "address": addr,
            "valid": True,
            "address_network": "any",
            "kind": "account",
            "type": "treasury",
        }
    decoded = bech32m_decode(addr)
    if decoded is None:
        raise ToolError("Invalid address checksum: not a valid bech32m string")
    hrp, data5 = decoded
    if hrp not in _NETWORK_BY_HRP:
        raise ToolError(
            "Unknown address prefix: expected pc1 (mainnet) or tpc1 (testnet or localnet)"
        )
    type_byte, payload = _address_body(data5)
    return {
        "address": addr.lower(),
        "valid": True,
        "address_network": _NETWORK_BY_HRP[hrp],
        "hrp": hrp,
        "kind": "validator" if type_byte == _VALIDATOR_ADDR_TYPE else "account",
        "type": _ADDR_TYPES[type_byte],
        "type_number": type_byte,
        "hash_hex": bytes(payload).hex(),
    }


def validate_height(height: int, current_height: int | None = None) -> int:
    """height >= 1; fail fast above the current chain height when it is known."""
    if isinstance(height, bool) or not isinstance(height, int) or height < 1:
        raise ToolError(f"Invalid height {height!r}: expected an integer >= 1")
    if current_height is not None and height > current_height:
        raise ToolError(f"Height {height} is above the current chain height {current_height}")
    return height


def _validate_64hex(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != _HASH_LEN
        or not set(value) <= set(string.hexdigits.lower())
    ):
        raise ToolError(f"Invalid {label}: expected exactly 64 lowercase hex characters")
    return value


def validate_txid(txid: str) -> str:
    """Exactly 64 lowercase hex characters (settled live)."""
    return _validate_64hex(txid, "transaction id")


def validate_hash(h: str) -> str:
    """Exactly 64 lowercase hex characters (block hashes)."""
    return _validate_64hex(h, "block hash")


def validate_raw_hex(raw: str) -> str:
    """Even-length hex, bounded, before check_transaction / decode_raw_transaction.

    Uppercase is accepted on purpose: hex bytes are case-insensitive to the
    node's decoder, so tightening would only invent a client-side rule."""
    if (
        not isinstance(raw, str)
        or not raw
        or len(raw) > _RAW_HEX_MAX_CHARS
        or len(raw) % 2
        or not set(raw) <= _HEX
    ):
        raise ToolError(
            f"Invalid raw transaction hex: even-length hex, at most {_RAW_HEX_MAX_CHARS} chars"
        )
    return raw


def validate_enum(value: int, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ToolError(f"Invalid {name}: expected an integer {lo}-{hi}, got {value!r}")
    return value


def validate_block_verbosity(v: int) -> int:
    return validate_enum(v, "verbosity", VERBOSITY_MIN, VERBOSITY_MAX)


def validate_tx_verbosity(v: int) -> int:
    return validate_enum(v, "verbosity", VERBOSITY_MIN, VERBOSITY_MAX)


def validate_payload_type(t: int) -> int:
    return validate_enum(t, "payload_type", PAYLOAD_TYPE_MIN, PAYLOAD_TYPE_MAX)


def validate_block_tx_limit(v: int) -> int:
    """1..500; the schema's list_cap is the max, the tool passes the user's limit."""
    return validate_enum(v, "tx_limit", 1, MAX_TX_LIMIT)


def validate_pool_limit(v: int) -> int:
    """1..1000 (get_mempool limit)."""
    return validate_enum(v, "limit", 1, MAX_POOL_LIMIT)


# PactusScan's own page maximum; above it the API quietly sends 25 rows.
MAX_HISTORY_LIMIT = 100
MAX_HISTORY_PAGE = 1_000_000


def validate_history_page(v: int) -> int:
    """1..1,000,000 (get_address_history page)."""
    return validate_enum(v, "page", 1, MAX_HISTORY_PAGE)


def validate_history_limit(v: int) -> int:
    """1..100 (get_address_history limit): refused, never silently changed."""
    return validate_enum(v, "limit", 1, MAX_HISTORY_LIMIT)


def validate_validator_number(n: int) -> int:
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ToolError(f"Invalid validator number {n!r}: expected an integer >= 0")
    return n


def validate_fee_amount(v: int) -> int:
    """nanopac integer >= 0 (estimate_fee / check_transaction amount)."""
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ToolError(f"Invalid amount {v!r}: expected an integer >= 0 in nanopac")
    return v


def validate_verify_message(
    message: object, signature: object, public_key: object, network: str
) -> tuple[str, str, str]:
    if not isinstance(message, str) or not message or len(message) > _VERIFY_MSG_MAX_CHARS:
        raise ToolError(
            f"Invalid message: a non-empty string of at most {_VERIFY_MSG_MAX_CHARS} characters"
        )
    if (
        not isinstance(signature, str)
        or not signature
        or len(signature) > _VERIFY_SIG_MAX_CHARS
        or len(signature) % 2
        or not set(signature) <= _HEX
    ):
        raise ToolError(
            f"Invalid signature: even-length hex of at most {_VERIFY_SIG_MAX_CHARS} characters"
        )
    pk = _validate_public_key(public_key, network)
    return message, signature, pk


def _validate_public_key(public_key: object, network: str) -> str:
    if not isinstance(public_key, str):
        raise ToolError(f"Invalid public key: expected a string, got {type(public_key).__name__}")
    decoded = bech32m_decode(public_key)
    if decoded is None:
        raise ToolError("Invalid public key checksum: not a valid bech32m string")
    hrp, data5 = decoded
    expected_hrp = PUBKEY_HRP[network]
    if hrp != expected_hrp:
        preview = public_key if len(public_key) <= 12 else public_key[:12] + "..."
        raise ToolError(
            f"Wrong network prefix: got {preview}, expected {expected_hrp}1 "
            f"(PACTUS_NETWORK={network}; set PACTUS_NETWORK for other-network keys)"
        )
    if not data5:
        raise ToolError("Invalid public key: missing type group")
    if data5[0] not in _PUBKEY_TYPES:
        raise ToolError(f"Unknown public key type: {data5[0]} (expected 1, 3 or 4)")
    return public_key


# group Unsigned-transaction builders — enforceable subset of the protocol
# BasicChecks (v1.17.0); the node still decides the BLS pubkey/receiver match
# and all state-level facts.


def validate_tx_amount(value: object, label: str = "amount") -> int:
    """Nanopac, 0..MaxNanoPAC (transfer/withdraw amount, fee, stake).

    Bool is refused HERE; at the MCP boundary the SDK coerces JSON true to
    1 before the handler, so a bool over the wire becomes a tiny amount the
    external signer still has to approve (known residual, documented)."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_NANOPAC:
        raise ToolError(
            f"Invalid {label} {value!r}: expected an integer 0-{MAX_NANOPAC} in nanopac"
        )
    return value


def validate_uint32(value: object, label: str) -> int:
    """Wire uint32: lock_time and delegate_expiry (0 is a legal sentinel)."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_UINT32:
        raise ToolError(f"Invalid {label} {value!r}: expected an integer 0-{MAX_UINT32}")
    return value


def validate_memo(memo: object) -> str:
    """At most 64 BYTES (the Go-side len), not characters: 40 two-byte glyphs
    are 80 bytes and the node's BasicCheck would refuse them."""
    if not isinstance(memo, str):
        raise ToolError(f"Invalid memo: expected a string, got {type(memo).__name__}")
    size = len(memo.encode("utf-8"))
    if size > MAX_MEMO_BYTES:
        raise ToolError(f"Invalid memo: at most {MAX_MEMO_BYTES} bytes, got {size}")
    return memo


def _address_of_type(value: object, network: str, label: str, kind: str) -> str:
    """validate_address plus the per-field TYPE constraint (see the constants)."""
    if not isinstance(value, str):
        raise ToolError(f"Invalid {label}: expected a string, got {type(value).__name__}")
    if value == TREASURY_ADDRESS:
        if kind == "account":
            return value  # the treasury literal IS an account address
        raise ToolError(f"Invalid {label}: the treasury literal is not a validator address")
    validate_address(value, network)
    decoded = bech32m_decode(value)
    if decoded is None:  # unreachable: validate_address guarantees valid bech32m
        raise ToolError(f"Invalid {label}: not a valid address")
    type_byte = decoded[1][0]
    if kind == "account" and type_byte not in _ACCOUNT_ADDR_TYPES:
        raise ToolError(
            f"Invalid {label}: got a {_ADDR_TYPES[type_byte]} address, "
            "expected an account address (BLS, ed25519 or secp256k1)"
        )
    if kind == "validator" and type_byte != _VALIDATOR_ADDR_TYPE:
        raise ToolError(
            f"Invalid {label}: got a {_ADDR_TYPES[type_byte]} address, "
            "expected a validator address (type 1)"
        )
    return value


def validate_account_address(value: object, network: str, label: str) -> str:
    return _address_of_type(value, network, label, "account")


def validate_validator_address(value: object, network: str, label: str) -> str:
    return _address_of_type(value, network, label, "validator")


def validate_destination_address(value: object, network: str, label: str) -> str:
    """Broadcast allowlist entry: a valid account OR validator address of this
    network. A bond's destination is a validator address; the treasury literal
    is an account. Everything else (wrong HRP, bad checksum, other type) is a
    startup error, not a silent empty allowlist."""
    if not isinstance(value, str):
        raise ToolError(f"Invalid {label}: expected a string, got {type(value).__name__}")
    if value == TREASURY_ADDRESS:
        return value
    validate_address(value, network)
    decoded = bech32m_decode(value)
    if decoded is None:  # unreachable: validate_address guarantees valid bech32m
        raise ToolError(f"Invalid {label}: not a valid address")
    type_byte = decoded[1][0]
    if type_byte not in _ACCOUNT_ADDR_TYPES and type_byte != _VALIDATOR_ADDR_TYPE:
        raise ToolError(
            f"Invalid {label}: got a {_ADDR_TYPES[type_byte]} address, "
            "expected an account or validator address"
        )
    return value


def validate_bls_public_key(value: object, network: str) -> str:
    """bond's optional public_key: "" (absent) or a BLS key (bech32m type 1).

    The node still checks the key against the receiver (BLS crypto); the
    client checks only the enforceable format.
    """
    if value == "":
        return ""
    key = _validate_public_key(value, network)
    decoded = bech32m_decode(key)
    if decoded is not None and decoded[1][0] != 1:
        raise ToolError(
            f"Invalid public_key: got a {_PUBKEY_TYPES[decoded[1][0]]} key, expected BLS (type 1)"
        )
    return key


def validate_delegate_share(value: object) -> int:
    """0..MaxDelegateOwnerRewardShare (70% in 1e9 scale), divisible by 32."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= MAX_DELEGATE_SHARE
    ):
        raise ToolError(
            f"Invalid delegate_share {value!r}: expected an integer 0-{MAX_DELEGATE_SHARE}"
        )
    if value % _DELEGATE_SHARE_STEP:
        raise ToolError(
            f"Invalid delegate_share {value!r}: expected an integer divisible by "
            f"{_DELEGATE_SHARE_STEP} (the commission step)"
        )
    return value


def validate_batch_recipients(recipients: object, network: str) -> list[dict[str, int | str]]:
    """The wire form: [{"receiver": <account>, "amount": <nanopac>}, ...].

    2..8 recipients (protocol maxBatchRecipients = 8), no duplicate receivers,
    each amount strictly positive, the total within MaxNanoPAC.
    """
    if not isinstance(recipients, list):
        raise ToolError(
            f"Invalid recipients: expected a list of {MIN_BATCH_RECIPIENTS}-"
            f"{MAX_BATCH_RECIPIENTS} recipient objects, got {type(recipients).__name__}"
        )
    if not MIN_BATCH_RECIPIENTS <= len(recipients) <= MAX_BATCH_RECIPIENTS:
        raise ToolError(
            f"Invalid recipients: expected {MIN_BATCH_RECIPIENTS}-{MAX_BATCH_RECIPIENTS} "
            f"recipients, got {len(recipients)}"
        )
    seen: set[str] = set()
    total = 0
    wire: list[dict[str, int | str]] = []
    for i, item in enumerate(recipients):
        label = f"recipients[{i}]"
        if not isinstance(item, dict):
            raise ToolError(f"Invalid {label}: expected an object with receiver and amount")
        if set(item) != {"receiver", "amount"}:
            raise ToolError(f"Invalid {label}: expected exactly the keys receiver and amount")
        receiver = validate_account_address(item["receiver"], network, f"{label}.receiver")
        amount = validate_tx_amount(item["amount"], f"{label}.amount")
        if amount < 1:
            raise ToolError(
                f"Invalid {label}.amount: expected an integer 1-{MAX_NANOPAC} "
                "(a batch recipient cannot be 0)"
            )
        if receiver in seen:
            raise ToolError(f"Invalid {label}: duplicate receiver")
        seen.add(receiver)
        total += amount
        wire.append({"receiver": receiver, "amount": amount})
    if total > MAX_NANOPAC:
        raise ToolError(
            f"Invalid recipients: total amount {total} exceeds {MAX_NANOPAC} (MaxNanoPAC)"
        )
    return wire
