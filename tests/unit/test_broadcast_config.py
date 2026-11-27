"""The broadcast gate env vars (fail closed, exactly "1")."""

from __future__ import annotations

import pytest

from pactus_chain_mcp.config import Config, ConfigError, load_config


@pytest.mark.parametrize("raw", ["0", "", "true", "2", " 1", "1 ", "yes"])
def test_enable_broadcast_refuses_any_value_other_than_1(raw: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_ENABLE_BROADCAST"):
        load_config({"PACTUS_ENABLE_BROADCAST": raw})


def test_enable_broadcast_1_enables() -> None:
    assert load_config({"PACTUS_ENABLE_BROADCAST": "1"}).broadcast_enabled


@pytest.mark.parametrize("raw", ["0", "", "true", "2", " 1", "1 ", "yes"])
def test_mainnet_broadcast_refuses_any_value_other_than_1(raw: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_ALLOW_MAINNET_BROADCAST"):
        load_config({"PACTUS_ALLOW_MAINNET_BROADCAST": raw})


def test_mainnet_broadcast_1_enables() -> None:
    assert load_config({"PACTUS_ALLOW_MAINNET_BROADCAST": "1"}).mainnet_broadcast_enabled


def test_unset_gates_are_off() -> None:
    cfg = load_config({})
    assert cfg.broadcast_enabled is False
    assert cfg.mainnet_broadcast_enabled is False


def test_both_gates_on() -> None:
    cfg = load_config({"PACTUS_ENABLE_BROADCAST": "1", "PACTUS_ALLOW_MAINNET_BROADCAST": "1"})
    assert cfg.broadcast_enabled and cfg.mainnet_broadcast_enabled


def test_positional_config_keeps_gates_off() -> None:
    cfg = Config("http://127.0.0.1:8545", "localnet", None, None, 15.0, 1024)
    assert cfg.broadcast_enabled is False
    assert cfg.mainnet_broadcast_enabled is False
    # Spend-guard fields default to off/open: no cap, no allowlist, local state.
    assert cfg.broadcast_max_nano is None
    assert cfg.broadcast_daily_max_nano is None
    assert cfg.broadcast_allow_addresses == frozenset()
    assert cfg.broadcast_state_dir == "local"
    assert cfg.read_rate_per_min == 120


# --- the spend-guard settings (fail closed) --------------------------------------

ADDR_ED25519 = "tpc1rdgtxqzddp58vy9486wnmltq74z7vrd4583le4q"
ADDR_VALIDATOR = "tpc1plz9mhdvxyfv8agf5dj43re9m3meyee5q52wzmv"


@pytest.mark.parametrize("raw", ["0", "-5", "abc", "1.5", ""])
def test_broadcast_cap_refuses_non_positive_or_non_integer(raw: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_BROADCAST_MAX_NANOPAC"):
        load_config({"PACTUS_BROADCAST_MAX_NANOPAC": raw})
    with pytest.raises(ConfigError, match="PACTUS_BROADCAST_DAILY_MAX_NANOPAC"):
        load_config({"PACTUS_BROADCAST_DAILY_MAX_NANOPAC": raw})


@pytest.mark.parametrize(
    "raw, expected", [("1", 1), ("42000000000000000", 42_000_000_000_000_000), (" 7 ", 7)]
)
def test_broadcast_cap_parses_integer_nano(raw: str, expected: int) -> None:
    cfg = load_config({"PACTUS_BROADCAST_MAX_NANOPAC": raw})
    assert cfg.broadcast_max_nano == expected
    cfg = load_config({"PACTUS_BROADCAST_DAILY_MAX_NANOPAC": raw})
    assert cfg.broadcast_daily_max_nano == expected


def test_allowlist_unset_or_empty_is_open() -> None:
    assert load_config({}).broadcast_allow_addresses == frozenset()
    assert (
        load_config({"PACTUS_BROADCAST_ALLOW_ADDRESSES": ""}).broadcast_allow_addresses
        == frozenset()
    )


def test_allowlist_parses_comma_separated_with_whitespace() -> None:
    cfg = load_config({"PACTUS_BROADCAST_ALLOW_ADDRESSES": f" {ADDR_ED25519} , {ADDR_VALIDATOR} "})
    assert cfg.broadcast_allow_addresses == frozenset({ADDR_ED25519, ADDR_VALIDATOR})


def test_allowlist_accepts_account_and_validator_addresses() -> None:
    # a bond's destination is a validator address: both kinds must be listable
    cfg = load_config({"PACTUS_BROADCAST_ALLOW_ADDRESSES": ADDR_VALIDATOR})
    assert cfg.broadcast_allow_addresses == frozenset({ADDR_VALIDATOR})


@pytest.mark.parametrize(
    "raw",
    [
        f"{ADDR_ED25519},,",  # stray comma
        ",",
        "tpc1",  # too short
        "not-an-address",
        "pc1rdgtxqzddp58vy9486wnmltq74z7vrd4583le4q",  # mainnet HRP on a localnet server
        ADDR_ED25519[:-1] + ("q" if ADDR_ED25519[-1] != "q" else "Q"),  # breaks the checksum
    ],
)
def test_allowlist_refuses_bad_entry_naming_the_var(raw: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_BROADCAST_ALLOW_ADDRESSES"):
        load_config({"PACTUS_BROADCAST_ALLOW_ADDRESSES": raw})


def test_state_dir_defaults_and_parses() -> None:
    assert load_config({}).broadcast_state_dir == "local"
    assert (
        load_config({"PACTUS_BROADCAST_STATE_DIR": "/var/pactus/"}).broadcast_state_dir
        == "/var/pactus"
    )
    assert load_config({"PACTUS_BROADCAST_STATE_DIR": "  data  "}).broadcast_state_dir == "data"
    with pytest.raises(ConfigError, match="PACTUS_BROADCAST_STATE_DIR"):
        load_config({"PACTUS_BROADCAST_STATE_DIR": "   "})


@pytest.mark.parametrize("raw", ["-1", "abc", "1.5", ""])
def test_read_rate_refuses_invalid(raw: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_READ_CALLS_PER_MINUTE"):
        load_config({"PACTUS_READ_CALLS_PER_MINUTE": raw})


@pytest.mark.parametrize("raw, expected", [("0", 0), ("120", 120), ("999", 999)])
def test_read_rate_parses(raw: str, expected: int) -> None:
    assert load_config({"PACTUS_READ_CALLS_PER_MINUTE": raw}).read_rate_per_min == expected
