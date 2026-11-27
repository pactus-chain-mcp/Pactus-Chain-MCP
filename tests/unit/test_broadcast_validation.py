"""The builder input validators (protocol bounds, per-field types).

Every test pins the exact failure string, so a message drift is a red gate.
The client enforces the ENFORCEABLE SUBSET of the v1.17.0 BasicChecks; the
node still decides the BLS pubkey/receiver match and the state-level facts.
"""

from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from pactus_chain_mcp.validation import (
    MAX_DELEGATE_SHARE,
    MAX_NANOPAC,
    MAX_UINT32,
    TREASURY_ADDRESS,
    bech32m_decode,
    bech32m_encode,
    validate_account_address,
    validate_batch_recipients,
    validate_bls_public_key,
    validate_delegate_share,
    validate_memo,
    validate_tx_amount,
    validate_uint32,
    validate_validator_address,
)

# Localnet (tpc) fixtures, the same live-settled values test_validation.py uses.
ADDR_VALIDATOR = "tpc1plz9mhdvxyfv8agf5dj43re9m3meyee5q52wzmv"  # type 1
ADDR_BLS = "tpc1z2z6q7ylz9xkavmwrkw904pr0vvprwg5y9kzqw0"  # type 2
ADDR_ED25519 = "tpc1rdgtxqzddp58vy9486wnmltq74z7vrd4583le4q"  # type 3
PUBKEY_ED25519 = "tpublic1rfj66ha4d08alt2auet7vy6wctnfx28k5hzzmtp5lysdwmu99hg5scpg5ya"

_PK5 = bech32m_decode(PUBKEY_ED25519)
_ADDR5 = bech32m_decode(ADDR_ED25519)
assert _PK5 is not None and _ADDR5 is not None
PK_PAYLOAD = _PK5[1][1:]
ADDR5 = _ADDR5[1]
# Same key payload, type byte 1: a BLS-format key for the tpublic HRP.
PUBKEY_BLS = bech32m_encode("tpublic", [1] + PK_PAYLOAD)
# Same address payload, mainnet HRP: the wrong-network case.
ADDR_MAINNET = bech32m_encode("pc", ADDR5)


def _distinct_accounts(n: int) -> list[str]:
    """n distinct valid localnet account addresses (type 3) from the fixture."""
    data5 = ADDR5
    out = []
    for i in range(n):
        d5 = list(data5)
        d5[-1] = (d5[-1] + i) % 32
        out.append(bech32m_encode("tpc", d5))
    return out


# --- amounts, uint32, memo ------------------------------------------------------


@pytest.mark.parametrize("value", [0, 1, MAX_NANOPAC])
def test_tx_amount_accepts_bounds(value: int) -> None:
    assert validate_tx_amount(value, "amount") == value


@pytest.mark.parametrize("value", [-1, MAX_NANOPAC + 1, True, False, "5", 1.5])
def test_tx_amount_refuses_out_of_bounds_and_wrong_types(value: object) -> None:
    with pytest.raises(ToolError, match="Invalid amount"):
        validate_tx_amount(value, "amount")


@pytest.mark.parametrize("value", [0, 1, MAX_UINT32])
def test_uint32_accepts_bounds(value: int) -> None:
    assert validate_uint32(value, "lock_time") == value


@pytest.mark.parametrize("value", [-1, MAX_UINT32 + 1, True, "1"])
def test_uint32_refuses_out_of_bounds_and_wrong_types(value: object) -> None:
    with pytest.raises(ToolError, match="Invalid lock_time"):
        validate_uint32(value, "lock_time")


def test_memo_accepts_up_to_64_bytes() -> None:
    assert validate_memo("") == ""
    assert validate_memo("a" * 64) == "a" * 64
    assert validate_memo("\u00e9" * 32) == "\u00e9" * 32  # 64 bytes in utf-8


def test_memo_counts_bytes_not_characters() -> None:
    with pytest.raises(ToolError, match="at most 64 bytes, got 66"):
        validate_memo("\u00e9" * 33)
    with pytest.raises(ToolError, match="at most 64 bytes, got 65"):
        validate_memo("a" * 65)


def test_memo_refuses_non_string() -> None:
    with pytest.raises(ToolError, match="Invalid memo: expected a string"):
        validate_memo(123)


# --- address type per field -----------------------------------------------------


@pytest.mark.parametrize("addr", [ADDR_ED25519, ADDR_BLS, TREASURY_ADDRESS])
def test_account_address_accepts_account_types(addr: str) -> None:
    assert validate_account_address(addr, "localnet", "sender") == addr


def test_account_address_refuses_validator_type() -> None:
    with pytest.raises(ToolError, match="Invalid sender: got a validator address"):
        validate_account_address(ADDR_VALIDATOR, "localnet", "sender")


def test_account_address_refuses_wrong_network() -> None:
    with pytest.raises(ToolError, match="Wrong network prefix"):
        validate_account_address(ADDR_MAINNET, "localnet", "sender")


def test_account_address_refuses_non_string() -> None:
    with pytest.raises(ToolError, match="Invalid sender: expected a string"):
        validate_account_address(7, "localnet", "sender")


def test_validator_address_accepts_type_1() -> None:
    assert (
        validate_validator_address(ADDR_VALIDATOR, "localnet", "validator_address")
        == ADDR_VALIDATOR
    )


@pytest.mark.parametrize("addr", [ADDR_ED25519, ADDR_BLS, TREASURY_ADDRESS])
def test_validator_address_refuses_account_types(addr: str) -> None:
    if addr == TREASURY_ADDRESS:
        with pytest.raises(ToolError, match="the treasury literal is not a validator address"):
            validate_validator_address(addr, "localnet", "validator_address")
    else:
        with pytest.raises(ToolError, match="expected a validator address \\(type 1\\)"):
            validate_validator_address(addr, "localnet", "validator_address")


# --- BLS public key, delegate share ---------------------------------------------


def test_bls_public_key_accepts_empty_and_bls() -> None:
    assert validate_bls_public_key("", "localnet") == ""
    assert validate_bls_public_key(PUBKEY_BLS, "localnet") == PUBKEY_BLS


def test_bls_public_key_refuses_ed25519_key() -> None:
    with pytest.raises(ToolError, match="expected BLS \\(type 1\\)"):
        validate_bls_public_key(PUBKEY_ED25519, "localnet")


def test_bls_public_key_refuses_wrong_network_and_non_string() -> None:
    mainnet_key = bech32m_encode("public", [1] + PK_PAYLOAD)
    with pytest.raises(ToolError, match="Wrong network prefix"):
        validate_bls_public_key(mainnet_key, "localnet")
    with pytest.raises(ToolError, match="Invalid public key: expected a string"):
        validate_bls_public_key(3, "localnet")


@pytest.mark.parametrize("value", [0, 32, MAX_DELEGATE_SHARE])
def test_delegate_share_accepts_bounds(value: int) -> None:
    assert validate_delegate_share(value) == value


def test_delegate_share_refuses_non_divisible_by_32() -> None:
    with pytest.raises(ToolError, match="divisible by 32"):
        validate_delegate_share(31)


@pytest.mark.parametrize("value", [-1, MAX_DELEGATE_SHARE + 1, True, 0.5])
def test_delegate_share_refuses_out_of_bounds_and_wrong_types(value: object) -> None:
    with pytest.raises(ToolError, match="Invalid delegate_share"):
        validate_delegate_share(value)


# --- batch recipients -----------------------------------------------------------


def _recipient(receiver: str = ADDR_ED25519, amount: int = 1) -> dict[str, int | str]:
    return {"receiver": receiver, "amount": amount}


def test_batch_recipients_accepts_two_and_eight() -> None:
    two = [_recipient(), _recipient(ADDR_BLS)]
    assert validate_batch_recipients(two, "localnet") == two
    eight = [_recipient(addr) for addr in _distinct_accounts(8)]
    assert validate_batch_recipients(eight, "localnet") == eight


def test_batch_recipients_refuses_one_and_nine() -> None:
    with pytest.raises(ToolError, match="expected 2-8"):
        validate_batch_recipients([_recipient()], "localnet")
    with pytest.raises(ToolError, match="expected 2-8"):
        validate_batch_recipients([_recipient()] * 9, "localnet")


def test_batch_recipients_refuses_duplicate_receiver() -> None:
    with pytest.raises(ToolError, match="duplicate receiver"):
        validate_batch_recipients([_recipient(), _recipient()], "localnet")


def test_batch_recipients_refuses_zero_amount() -> None:
    with pytest.raises(ToolError, match="a batch recipient cannot be 0"):
        validate_batch_recipients([_recipient(amount=0), _recipient(ADDR_BLS)], "localnet")


def test_batch_recipients_refuses_total_above_max() -> None:
    over = MAX_NANOPAC + 1
    with pytest.raises(ToolError, match=r"exceeds \d+ \(MaxNanoPAC\)"):
        validate_batch_recipients(
            [_recipient(ADDR_ED25519, over // 2), _recipient(ADDR_BLS, over // 2 + 1)], "localnet"
        )


def test_batch_recipients_refuses_non_dict_item_and_extra_keys() -> None:
    with pytest.raises(ToolError, match="expected an object with receiver and amount"):
        validate_batch_recipients(["nope", _recipient(ADDR_BLS)], "localnet")
    with pytest.raises(ToolError, match="expected exactly the keys receiver and amount"):
        validate_batch_recipients([{**_recipient(), "note": "x"}, _recipient(ADDR_BLS)], "localnet")


def test_batch_recipients_refuses_validator_receiver() -> None:
    with pytest.raises(ToolError, match="Invalid recipients\\[0\\].receiver"):
        validate_batch_recipients([_recipient(ADDR_VALIDATOR), _recipient(ADDR_BLS)], "localnet")
