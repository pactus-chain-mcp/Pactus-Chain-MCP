"""Input validation, incl. the abuse set and bech32m proofs.

bech32m correctness is proven three ways: roundtrip on live localnet
addresses (live fixtures), cross-check against the probe's independent
implementation on random data, and the checksum/corruption failures below.
"""

from __future__ import annotations

import importlib.util
import random
import types
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from pactus_chain_mcp import validation
from pactus_chain_mcp.validation import (
    TREASURY_ADDRESS,
    bech32m_decode,
    bech32m_encode,
    validate_address,
    validate_block_tx_limit,
    validate_block_verbosity,
    validate_fee_amount,
    validate_hash,
    validate_height,
    validate_payload_type,
    validate_pool_limit,
    validate_raw_hex,
    validate_tx_verbosity,
    validate_txid,
    validate_validator_number,
    validate_verify_message,
)

# Live localnet addresses from the fixtures (node-accepted ground truth).
ADDR_VALIDATOR = "tpc1plz9mhdvxyfv8agf5dj43re9m3meyee5q52wzmv"  # type 1 (recorded node answer)
ADDR_BLS = "tpc1z2z6q7ylz9xkavmwrkw904pr0vvprwg5y9kzqw0"  # type 2 (recorded node answer)
ADDR_ED25519 = "tpc1rdgtxqzddp58vy9486wnmltq74z7vrd4583le4q"  # type 3 (recorded node answer)

PROBE = Path(__file__).parent.parent.parent / "dev" / "probe.py"


def _load_probe() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("probe_for_test", PROBE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bech32_encode(hrp: str, data5: list[int]) -> str:
    """BIP-173 (non-m) encoding, to prove the check enforces the m constant."""
    checksum = validation._polymod(validation._hrp_expand(hrp) + data5 + [0] * 6) ^ 1
    out = [hrp + "1"] + [validation._CHARSET[d] for d in data5]
    for i in range(5, -1, -1):
        out.append(validation._CHARSET[(checksum >> (5 * i)) & 31])
    return "".join(out)


# --- bech32m primitive ------------------------------------------------------


@pytest.mark.parametrize("addr", [ADDR_VALIDATOR, ADDR_BLS, ADDR_ED25519])
def test_fixture_addresses_roundtrip(addr: str) -> None:
    decoded = bech32m_decode(addr)
    assert decoded is not None
    hrp, data5 = decoded
    assert hrp == "tpc"
    assert bech32m_encode(hrp, data5) == addr


def test_fixture_address_types() -> None:
    # Type byte is the first 5-bit group; payload is 20 bytes.
    for addr, type_byte in [(ADDR_VALIDATOR, 1), (ADDR_BLS, 2), (ADDR_ED25519, 3)]:
        decoded = bech32m_decode(addr)
        assert decoded is not None
        hrp, data5 = decoded
        assert hrp == "tpc"
        assert data5[0] == type_byte
        payload = validation._five_to_eight(data5[1:])
        assert payload is not None and len(payload) == 20


def test_cross_check_against_probe() -> None:
    """My implementation and the probe's (live-verified) must agree both ways."""
    probe = _load_probe()
    rng = random.Random(20261110)
    for _ in range(50):
        hrp = rng.choice(["pc", "tpc", "public", "tsecret"])
        data5 = [rng.randrange(32) for _ in range(rng.randrange(0, 100))]
        assert bech32m_decode(probe.bech32m_encode(hrp, data5)) == (hrp, data5)
        assert probe.bech32m_decode(bech32m_encode(hrp, data5)) == (hrp, data5)


def test_bip173_checksum_not_accepted() -> None:
    data5 = [1, 2, 3, 4, 5, 6]
    assert bech32m_decode(_bech32_encode("tpc", data5)) is None


def test_decode_empty_data_roundtrip() -> None:
    s = bech32m_encode("a", [])
    assert bech32m_decode(s) == ("a", [])


@pytest.mark.parametrize("bad", ["", "1", "tpc1", "tpc1q", "tpc1qp", "tpc1qpzry9x8gf2tvdw0s"])
def test_decode_rejects_structurally(bad: str) -> None:
    assert bech32m_decode(bad) is None


# --- validate_address: abuse set --------------------------------------------


@pytest.mark.parametrize("addr", [ADDR_VALIDATOR, ADDR_BLS, ADDR_ED25519, TREASURY_ADDRESS])
def test_valid_addresses_accepted(addr: str) -> None:
    assert validate_address(addr, "localnet") == addr
    assert validate_address(addr, "testnet") == addr  # tpc HRP


def test_treasury_is_network_independent() -> None:
    assert validate_address(TREASURY_ADDRESS, "mainnet") == TREASURY_ADDRESS


@pytest.mark.parametrize("bad", ["0" * 24, "0" * 41, "0" * 43, "1" * 42])
def test_other_zero_strings_are_invalid(bad: str) -> None:
    with pytest.raises(ToolError):
        validate_address(bad, "localnet")


def test_wrong_hrp_rejected_with_fix() -> None:
    with pytest.raises(ToolError, match="Wrong network prefix"):
        validate_address(ADDR_ED25519, "mainnet")
    # The message carries the fix.
    with pytest.raises(
        ToolError, match=r"expected pc1 \(PACTUS_NETWORK=mainnet; set PACTUS_NETWORK"
    ):
        validate_address(ADDR_ED25519, "mainnet")


def test_mainnet_address_rejected_on_localnet() -> None:
    decoded = bech32m_decode(ADDR_ED25519)
    assert decoded is not None
    pc_addr = bech32m_encode("pc", decoded[1])
    with pytest.raises(ToolError, match="Wrong network prefix"):
        validate_address(pc_addr, "localnet")


def test_one_char_off_checksum_rejected() -> None:
    flipped = ADDR_ED25519[:-2] + ("q" if ADDR_ED25519[-2] != "q" else "p") + ADDR_ED25519[-1]
    with pytest.raises(ToolError, match="Invalid address checksum"):
        validate_address(flipped, "localnet")


def test_truncated_string_rejected() -> None:
    with pytest.raises(ToolError, match="Invalid address checksum"):
        validate_address(ADDR_ED25519[:-3], "localnet")


def test_uppercase_accepted_mixed_case_rejected() -> None:
    assert validate_address(ADDR_ED25519.upper(), "localnet") == ADDR_ED25519.upper()
    mixed = ADDR_ED25519[:-1] + ("Q" if ADDR_ED25519[-1] != "Q" else "q")
    with pytest.raises(ToolError, match="Invalid address checksum"):
        validate_address(mixed, "localnet")


def test_bad_charset_rejected() -> None:
    # 'b' is not in the bech32 charset.
    s = ADDR_ED25519.replace("p", "b", 1)
    with pytest.raises(ToolError, match="Invalid address checksum"):
        validate_address(s, "localnet")


def test_wrong_payload_length_rejected() -> None:
    probe = _load_probe()
    decoded = bech32m_decode(ADDR_ED25519)
    assert decoded is not None
    hrp, data5 = decoded
    type_byte = data5[0]
    payload20 = validation._five_to_eight(data5[1:])
    assert payload20 is not None and len(payload20) == 20
    # 21 payload bytes: the valid 20-byte payload plus one zero byte.
    payload21 = payload20 + [0]
    long5 = [type_byte] + probe._convertbits(payload21, 8, 5, True)
    with pytest.raises(ToolError, match="Invalid address length"):
        validate_address(bech32m_encode(hrp, long5), "localnet")
    # 19 payload bytes: drop one zero byte.
    payload19 = [0] * 19
    short5 = [type_byte] + probe._convertbits(payload19, 8, 5, True)
    with pytest.raises(ToolError, match="Invalid address length"):
        validate_address(bech32m_encode(hrp, short5), "localnet")


def test_unknown_type_byte_rejected() -> None:
    decoded = bech32m_decode(ADDR_ED25519)
    assert decoded is not None
    hrp, data5 = decoded
    with pytest.raises(ToolError, match="Unknown address type: 9"):
        validate_address(bech32m_encode(hrp, [9] + data5[1:]), "localnet")
    # Type 0 via bech32m is unreachable on the node; the literal is the only
    # treasury form, so a bech32m type-0 address must be rejected, not accepted.
    with pytest.raises(ToolError, match="Unknown address type: 0"):
        validate_address(bech32m_encode(hrp, [0] + data5[1:]), "localnet")


def test_non_string_address_rejected() -> None:
    with pytest.raises(ToolError, match="expected a string"):
        validate_address(12345, "localnet")  # type: ignore[arg-type]


# --- validate_height ---------------------------------------------------------


def test_height_boundaries() -> None:
    assert validate_height(1) == 1
    assert validate_height(1, current_height=1) == 1
    assert validate_height(999, current_height=1000) == 999


@pytest.mark.parametrize("bad", [0, -1, -100, True, 1.5, "10"])
def test_height_invalid_values(bad: object) -> None:
    with pytest.raises(ToolError, match="Invalid height"):
        validate_height(bad, current_height=100)  # type: ignore[arg-type]


def test_height_above_current_fails_fast_with_current_in_message() -> None:
    with pytest.raises(ToolError, match="above the current chain height 1234"):
        validate_height(2000, current_height=1234)


# --- validate_txid -----------------------------------------------------------


def test_txid_valid() -> None:
    txid = "0" * 32 + "a" * 32
    assert validate_txid(txid) == txid


@pytest.mark.parametrize(
    "bad",
    [
        "a" * 63,  # one short
        "a" * 65,  # one long
        "A" * 64,  # uppercase
        "a" * 32 + "g" * 31 + "a",  # non-hex
        "",
        "098f6efb" * 3,  # 48 chars
    ],
)
def test_txid_invalid(bad: str) -> None:
    with pytest.raises(ToolError, match="Invalid transaction id"):
        validate_txid(bad)


def test_txid_rejects_non_string() -> None:
    with pytest.raises(ToolError, match="Invalid transaction id"):
        validate_txid(None)  # type: ignore[arg-type]


# --- validate_raw_hex --------------------------------------------------------


def test_raw_hex_valid() -> None:
    assert validate_raw_hex("02010100") == "02010100"
    assert validate_raw_hex("A" * 16) == "A" * 16  # uppercase hex is fine for raw bytes


@pytest.mark.parametrize(
    "bad",
    [
        "abc",  # odd length
        "",  # empty
        "z" * 10,  # non-hex
        "ab" * (validation._RAW_HEX_MAX_CHARS // 2 + 1),  # 16 KB + 1 byte
        "a" * (validation._RAW_HEX_MAX_CHARS + 1),  # over the char cap
    ],
)
def test_raw_hex_invalid(bad: str) -> None:
    with pytest.raises(ToolError, match="Invalid raw transaction hex"):
        validate_raw_hex(bad)


def test_raw_hex_rejects_non_string() -> None:
    with pytest.raises(ToolError, match="Invalid raw transaction hex"):
        validate_raw_hex(123)  # type: ignore[arg-type]


# --- enums -------------------------------------------------------------------


@pytest.mark.parametrize("v", [0, 1, 2])
def test_verbosity_valid(v: int) -> None:
    assert validate_block_verbosity(v) == v
    assert validate_tx_verbosity(v) == v


@pytest.mark.parametrize("v", [-1, 3, 20, True, "1"])
def test_verbosity_invalid(v: object) -> None:
    with pytest.raises(ToolError, match="Invalid verbosity"):
        validate_block_verbosity(v)  # type: ignore[arg-type]


@pytest.mark.parametrize("t", [0, 1, 2, 3, 4, 5, 6, 7])
def test_payload_type_valid(t: int) -> None:
    assert validate_payload_type(t) == t


@pytest.mark.parametrize("t", [-1, 8, 100, True])
def test_payload_type_invalid(t: object) -> None:
    with pytest.raises(ToolError, match="Invalid payload_type"):
        validate_payload_type(t)  # type: ignore[arg-type]


# --- hash, limits, validator number, fee, verify_message -------------

HASH_OK = "ab" * 32


@pytest.mark.parametrize("h", [HASH_OK, "0" * 64])
def test_hash_valid(h: str) -> None:
    assert validate_hash(h) == h


@pytest.mark.parametrize("h", [HASH_OK.upper(), HASH_OK[:63], HASH_OK + "0", "", "g" * 64, 42])
def test_hash_invalid(h: object) -> None:
    with pytest.raises(ToolError, match="Invalid block hash"):
        validate_hash(h)  # type: ignore[arg-type]


@pytest.mark.parametrize("n", [0, 1, 4, 10**9])
def test_validator_number_valid(n: int) -> None:
    assert validate_validator_number(n) == n


@pytest.mark.parametrize("n", [-1, -100, True, False, "1", 1.0])
def test_validator_number_invalid(n: object) -> None:
    with pytest.raises(ToolError, match="Invalid validator number"):
        validate_validator_number(n)  # type: ignore[arg-type]


@pytest.mark.parametrize("v", [1, 50, 500])
def test_block_tx_limit_valid(v: int) -> None:
    assert validate_block_tx_limit(v) == v


@pytest.mark.parametrize("v", [0, 501, 10**6, True, "10"])
def test_block_tx_limit_invalid(v: object) -> None:
    with pytest.raises(ToolError, match="Invalid tx_limit"):
        validate_block_tx_limit(v)  # type: ignore[arg-type]


@pytest.mark.parametrize("v", [1, 100, 1000])
def test_pool_limit_valid(v: int) -> None:
    assert validate_pool_limit(v) == v


@pytest.mark.parametrize("v", [0, 1001, 10**6, True, "100"])
def test_pool_limit_invalid(v: object) -> None:
    with pytest.raises(ToolError, match="Invalid limit"):
        validate_pool_limit(v)  # type: ignore[arg-type]


@pytest.mark.parametrize("v", [0, 1, 10**9, 42 * 10**6 * 10**9])
def test_fee_amount_valid(v: int) -> None:
    assert validate_fee_amount(v) == v


@pytest.mark.parametrize("v", [-1, -(10**9), True, "10", 1.5])
def test_fee_amount_invalid(v: object) -> None:
    with pytest.raises(ToolError, match="Invalid amount"):
        validate_fee_amount(v)  # type: ignore[arg-type]


# Fixture 40 ground truth: valid ed25519 keypair, localnet HRP, 128-char hex sig.
VERIFY_MSG = "pactus-mcp-probe-message"
VERIFY_SIG = (
    "cd6666cd3ceec56fc0108b9c54c6cdc4540020532159228e820b7821bcde94bf"
    "7488cb8bf0e37f84526f2d430e2ef5893eb6afe92e7a4e53ea2c0720ba5c1c0c"
)
PUBKEY_ED25519 = "tpublic1rfj66ha4d08alt2auet7vy6wctnfx28k5hzzmtp5lysdwmu99hg5scpg5ya"


def _pubkey_with_hrp(hrp: str) -> str:
    decoded = bech32m_decode(PUBKEY_ED25519)
    assert decoded is not None
    return bech32m_encode(hrp, decoded[1])


def test_verify_message_valid() -> None:
    assert validate_verify_message(VERIFY_MSG, VERIFY_SIG, PUBKEY_ED25519, "localnet") == (
        VERIFY_MSG,
        VERIFY_SIG,
        PUBKEY_ED25519,
    )


def test_verify_message_accepts_mainnet_hrp_on_mainnet() -> None:
    mainnet_key = _pubkey_with_hrp("public")
    assert validate_verify_message(VERIFY_MSG, VERIFY_SIG, mainnet_key, "mainnet")[2] == mainnet_key


def test_verify_message_refuses_wrong_network_prefix() -> None:
    mainnet_key = _pubkey_with_hrp("public")
    with pytest.raises(ToolError, match="Wrong network prefix"):
        validate_verify_message(VERIFY_MSG, VERIFY_SIG, mainnet_key, "localnet")


@pytest.mark.parametrize("message", ["", "x" * 1025, 42, None, ["m"]])
def test_verify_message_bad_message(message: object) -> None:
    with pytest.raises(ToolError, match="Invalid message"):
        validate_verify_message(message, VERIFY_SIG, PUBKEY_ED25519, "localnet")


@pytest.mark.parametrize("sig", ["", "abc", "zz" * 10, "0" * 1026, 123])
def test_verify_message_bad_signature(sig: object) -> None:
    with pytest.raises(ToolError, match="Invalid signature"):
        validate_verify_message(VERIFY_MSG, sig, PUBKEY_ED25519, "localnet")


def test_verify_message_bad_key_checksum() -> None:
    corrupt = PUBKEY_ED25519[:-1] + ("q" if PUBKEY_ED25519[-1] != "q" else "p")
    with pytest.raises(ToolError, match="Invalid public key checksum"):
        validate_verify_message(VERIFY_MSG, VERIFY_SIG, corrupt, "localnet")


def test_verify_message_unknown_key_type() -> None:
    decoded = bech32m_decode(PUBKEY_ED25519)
    assert decoded is not None
    hrp, data5 = decoded
    bad = bech32m_encode(hrp, [2] + data5[1:])
    with pytest.raises(ToolError, match="Unknown public key type: 2"):
        validate_verify_message(VERIFY_MSG, VERIFY_SIG, bad, "localnet")


@pytest.mark.parametrize("key", [42, None, ""])
def test_verify_message_key_not_a_string(key: object) -> None:
    with pytest.raises(ToolError, match="Invalid public key"):
        validate_verify_message(VERIFY_MSG, VERIFY_SIG, key, "localnet")
