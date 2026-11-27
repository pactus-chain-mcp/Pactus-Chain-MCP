"""Config loader, every env combination incl. bad values."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from pactus_chain_mcp.config import (
    CHAIN_TYPE,
    HRP,
    PROVENANCE_CONFIGURED,
    PROVENANCE_PUBLIC,
    PUBLIC_RPC_WARNING,
    PUBLISHED_DEFAULTS,
    ConfigError,
    is_public_rpc_host,
    load_config,
    provenance_label,
    startup_note,
)


def cfg(env: Mapping[str, str]) -> Mapping[str, str]:
    return dict(env)


def test_defaults() -> None:
    c = load_config({})
    assert c.jsonrpc_url == "http://127.0.0.1:8545"
    assert c.network == "localnet"
    assert c.auth_user is None
    assert c.auth_pass is None
    assert c.timeout_s == 15.0
    assert c.cache_max_bytes == 64 * 1024 * 1024


@pytest.mark.parametrize("network", ["mainnet", "testnet", "localnet"])
def test_each_network_accepted(network: str) -> None:
    assert load_config({"PACTUS_NETWORK": network}).network == network


@pytest.mark.parametrize("bad", ["MAINNET", "local", "main net", "", "Pactus"])
def test_unknown_network_rejected(bad: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_NETWORK"):
        load_config({"PACTUS_NETWORK": bad})


def test_url_accepted_http_and_https() -> None:
    assert (
        load_config({"PACTUS_JSONRPC_URL": "http://10.0.0.5:8545"}).jsonrpc_url
        == "http://10.0.0.5:8545"
    )
    assert load_config({"PACTUS_JSONRPC_URL": "https://node.example:8545"}).jsonrpc_url == (
        "https://node.example:8545"
    )


@pytest.mark.parametrize("bad", ["ftp://x", "127.0.0.1:8545", "http://", "", "javascript:alert(1)"])
def test_bad_url_rejected(bad: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_JSONRPC_URL"):
        load_config({"PACTUS_JSONRPC_URL": bad})


@pytest.mark.parametrize(
    "url",
    [
        "http://user:secret@127.0.0.1:8545",
        "https://probeuser@node.example:8545",
        "http://127.0.0.1:8545",  # control: bare host still fine
    ],
)
def test_url_credentials_rejected_without_echoing_secret(url: str) -> None:
    if url == "http://127.0.0.1:8545":
        assert load_config({"PACTUS_JSONRPC_URL": url}).jsonrpc_url == url
        return
    with pytest.raises(ConfigError, match="must not contain credentials") as exc_info:
        load_config({"PACTUS_JSONRPC_URL": url})
    # The password must never surface in the error (it would hit stderr + every tool error).
    assert "secret" not in str(exc_info.value)
    assert "probeuser" not in str(exc_info.value)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://user:secret@host:8545",  # bad scheme, with credentials
        "http://user:secret@",  # credentials, empty host
    ],
)
def test_bad_url_with_credentials_never_echoes_secret(url: str) -> None:
    # The scheme/host check runs BEFORE the userinfo check: its message must
    # not leak the password either.
    with pytest.raises(ConfigError, match="PACTUS_JSONRPC_URL") as exc_info:
        load_config({"PACTUS_JSONRPC_URL": url})
    assert "secret" not in str(exc_info.value)
    assert "user" not in str(exc_info.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8545/?token=qx8secret",
        "http://127.0.0.1:8545#qx8secret",
        "http://127.0.0.1:8545/?a=b#qx8secret",
    ],
)
def test_url_query_and_fragment_rejected(url: str) -> None:
    # A JSON-RPC endpoint never needs a query or fragment; a token in there
    # would be echoed by the error messages. The
    # distinctive value must not surface in the refusal.
    with pytest.raises(ConfigError, match="must not contain a query or fragment") as exc_info:
        load_config({"PACTUS_JSONRPC_URL": url})
    assert "qx8secret" not in str(exc_info.value)


def test_auth_pair_accepted() -> None:
    c = load_config({"PACTUS_AUTH_USER": "u", "PACTUS_AUTH_PASS": "p"})
    assert (c.auth_user, c.auth_pass) == ("u", "p")


@pytest.mark.parametrize(
    "env",
    [
        {"PACTUS_AUTH_USER": "u"},
        {"PACTUS_AUTH_PASS": "p"},
    ],
)
def test_auth_pair_must_be_both(env: Mapping[str, str]) -> None:
    with pytest.raises(ConfigError, match="all-or-nothing"):
        load_config(cfg(env))


def test_timeout_values() -> None:
    assert load_config({"PACTUS_TIMEOUT_S": "0.5"}).timeout_s == 0.5
    assert load_config({"PACTUS_TIMEOUT_S": "30"}).timeout_s == 30.0


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "", "nan", "inf"])
def test_bad_timeout_rejected(bad: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_TIMEOUT_S"):
        load_config({"PACTUS_TIMEOUT_S": bad})


def test_cache_max_bytes_value() -> None:
    assert load_config({"PACTUS_CACHE_MAX_BYTES": "1048576"}).cache_max_bytes == 1048576


@pytest.mark.parametrize("bad", ["0", "-64", "1.5", "abc", ""])
def test_bad_cache_max_bytes_rejected(bad: str) -> None:
    with pytest.raises(ConfigError, match="PACTUS_CACHE_MAX_BYTES"):
        load_config({"PACTUS_CACHE_MAX_BYTES": bad})


def test_hrp_map_matches_settled_facts() -> None:
    # settled live: localnet is tpc (the earlier source reading said pc)
    assert HRP == {"mainnet": "pc", "testnet": "tpc", "localnet": "tpc"}
    assert CHAIN_TYPE == {"mainnet": 0, "testnet": 1, "localnet": 2}


def test_error_messages_name_the_fix() -> None:
    with pytest.raises(ConfigError, match="mainnet, testnet, localnet"):
        load_config({"PACTUS_NETWORK": "nope"})
    with pytest.raises(ConfigError, match="PACTUS_AUTH_USER"):
        load_config({"PACTUS_AUTH_PASS": "only-pass"})


# --- published (zero-config) defaults and provenance -------------------------


def test_published_defaults_apply_when_env_is_empty() -> None:
    c = load_config({}, defaults=PUBLISHED_DEFAULTS)
    assert c.jsonrpc_url == "https://bootstrap1.pactus.org/jsonrpc"
    assert c.network == "mainnet"


def test_published_default_host_is_a_documented_public_host() -> None:
    # The zero-config default must be one of the documented public hosts:
    # that is what turns the provenance warning on by default.
    assert is_public_rpc_host(PUBLISHED_DEFAULTS["PACTUS_JSONRPC_URL"])


def test_env_overrides_published_defaults() -> None:
    c = load_config(
        {"PACTUS_JSONRPC_URL": "http://10.0.0.5:8545", "PACTUS_NETWORK": "mainnet"},
        defaults=PUBLISHED_DEFAULTS,
    )
    assert c.jsonrpc_url == "http://10.0.0.5:8545"
    assert c.network == "mainnet"


def test_dev_entry_defaults_stay_localnet_own_node() -> None:
    # Mutation pin: a change of the dev defaults or of the published
    # fallback chain fails here — the dev entry must never pick up the
    # public testnet default on its own.
    c = load_config({})
    assert c.jsonrpc_url == "http://127.0.0.1:8545"
    assert c.network == "localnet"
    c = load_config({"PACTUS_JSONRPC_URL": "http://127.0.0.1:8545"})
    assert c.network == "localnet"


def test_empty_env_value_falls_through_to_nothing_and_refuses() -> None:
    # An empty (set) env value never falls through to a default: it must
    # fail validation instead.
    with pytest.raises(ConfigError, match="PACTUS_JSONRPC_URL"):
        load_config({"PACTUS_JSONRPC_URL": ""}, defaults=PUBLISHED_DEFAULTS)
    with pytest.raises(ConfigError, match="PACTUS_NETWORK"):
        load_config({"PACTUS_NETWORK": ""}, defaults=PUBLISHED_DEFAULTS)


@pytest.mark.parametrize(
    "url",
    [
        "https://testnet1.pactus.org/jsonrpc",
        "https://bootstrap1.pactus.org/jsonrpc",
        "https://node1.pactusscan.com/jsonrpc",
        "https://testnet1.pactus.org./jsonrpc",  # FQDN trailing dot
        "http://bootstrap2.pactus.org:443/jsonrpc",
    ],
)
def test_provenance_label_is_public_for_documented_hosts(url: str) -> None:
    assert provenance_label(url) == PROVENANCE_PUBLIC
    assert startup_note(url) == PUBLIC_RPC_WARNING
    assert "sees every query" in startup_note(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8545",
        "https://my-node.example.com/rpc",
        "https://testnet1.pactus.org.evil.com/jsonrpc",  # off the name list
    ],
)
def test_provenance_label_is_configured_for_other_endpoints(url: str) -> None:
    assert provenance_label(url) == PROVENANCE_CONFIGURED
    assert startup_note(url) == PROVENANCE_CONFIGURED
