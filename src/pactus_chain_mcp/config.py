"""Environment configuration for the server (env only, never in code)."""

from __future__ import annotations

import math
import os
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass

# Dev entry defaults (in-repo `python -m pactus_chain_mcp`): an own node.
DEFAULT_JSONRPC_URL = "http://127.0.0.1:8545"
DEFAULT_NETWORK = "localnet"
# Published entry defaults: the public community mainnet (reads only),
# zero env. The endpoint is surfaced at startup and in get_node_info
# (provenance below). Testnet is the practice option (explicit env).
PUBLISHED_DEFAULT_JSONRPC_URL = "https://bootstrap1.pactus.org/jsonrpc"
PUBLISHED_DEFAULT_NETWORK = "mainnet"
PUBLISHED_DEFAULTS: dict[str, str] = {
    "PACTUS_JSONRPC_URL": PUBLISHED_DEFAULT_JSONRPC_URL,
    "PACTUS_NETWORK": PUBLISHED_DEFAULT_NETWORK,
}
DEFAULT_TIMEOUT_S = 15.0
DEFAULT_CACHE_MAX_BYTES = 64 * 1024 * 1024
DEFAULT_STATE_DIR = "local"
DEFAULT_READ_RATE_PER_MIN = 120

NETWORKS = ("mainnet", "testnet", "localnet")
# Address HRP per network. Settled live: localnet uses tpc, not pc.
HRP = {"mainnet": "pc", "testnet": "tpc", "localnet": "tpc"}
# Public key HRP per network (v1.17.0 crypto.ToTestnetHRP/ToMainnetHRP).
PUBKEY_HRP = {"mainnet": "public", "testnet": "tpublic", "localnet": "tpublic"}
# chain_type reported by get_blockchain_info, per PACTUS_NETWORK (startup self-check).
CHAIN_TYPE = {"mainnet": 0, "testnet": 1, "localnet": 2}
# Known public RPC hosts (community registry, not Pactus-documented): a
# label check is not authentication, so a mainnet broadcast at one refuses
# at startup; testnet broadcast at the public testnet hosts stays allowed.
PUBLIC_RPC_HOSTS = frozenset(
    {
        "bootstrap1.pactus.org",
        "bootstrap2.pactus.org",
        "bootstrap3.pactus.org",
        "bootstrap4.pactus.org",
        "node1.pactusscan.com",
        "node2.pactusscan.com",
        "node3.pactusscan.com",
        "testnet1.pactus.org",
        "testnet2.pactus.org",
        "testnet3.pactus.org",
    }
)


class ConfigError(ValueError):
    """An env value is invalid. The message names the variable and the fix."""


@dataclass(frozen=True)
class Config:
    jsonrpc_url: str
    network: str
    auth_user: str | None
    auth_pass: str | None
    timeout_s: float
    cache_max_bytes: int
    # Broadcast gates (you flip them; a steered model cannot set
    # the server's env). Defaults keep positional construction working.
    broadcast_enabled: bool = False
    mainnet_broadcast_enabled: bool = False
    # Broadcast spend guards (all fail closed; a bad value refuses startup).
    broadcast_max_nano: int | None = None
    broadcast_daily_max_nano: int | None = None
    broadcast_allow_addresses: frozenset[str] = frozenset()
    broadcast_state_dir: str = DEFAULT_STATE_DIR
    read_rate_per_min: int = DEFAULT_READ_RATE_PER_MIN
    # Third-party lookups (PactusScan), on by default: addresses leave the
    # machine. PACTUS_ENABLE_ADDRESS_HISTORY=0 turns them off.
    address_history_enabled: bool = True


PROVENANCE_PUBLIC = "public community RPC"
PROVENANCE_CONFIGURED = "configured endpoint"
# The full startup warning for a public community RPC endpoint.
PUBLIC_RPC_WARNING = (
    "public community RPC: sees every query; cross-check numbers that matter on the explorer"
)


def is_public_rpc_host(jsonrpc_url: str) -> bool:
    """True when the URL points at a documented public community host.
    Same host matching as the broadcast refusal (lowercase, one trailing
    dot stripped)."""
    host = urllib.parse.urlsplit(jsonrpc_url).hostname
    if host is None:
        return False
    return host.removesuffix(".") in PUBLIC_RPC_HOSTS


def provenance_label(jsonrpc_url: str) -> str:
    """The fixed get_node_info provenance field (server-generated)."""
    return PROVENANCE_PUBLIC if is_public_rpc_host(jsonrpc_url) else PROVENANCE_CONFIGURED


def startup_note(jsonrpc_url: str) -> str:
    """The fixed startup line suffix: the full warning at a public host."""
    return PUBLIC_RPC_WARNING if is_public_rpc_host(jsonrpc_url) else PROVENANCE_CONFIGURED


def broadcast_public_host_refusal(config: Config) -> str | None:
    """The startup refusal for a mainnet broadcast at a known public host,
    or None when the check does not apply (another network, broadcast off,
    a host off the list). Static: it decides from the config alone, before
    any node call."""
    if config.network != "mainnet" or not config.broadcast_enabled:
        return None
    # .hostname is already lowercase; a single trailing dot is the FQDN
    # spelling of the same host and the parser keeps it, so strip it.
    host = urllib.parse.urlsplit(config.jsonrpc_url).hostname
    if host is None:
        return None
    host = host.removesuffix(".")
    if host not in PUBLIC_RPC_HOSTS:
        return None
    return (
        f"Broadcast refused: PACTUS_JSONRPC_URL points at a known public "
        f"mainnet host ({host}). Mainnet coins must not be broadcast through "
        "a third-party hop. Point PACTUS_JSONRPC_URL at your own node, or "
        "unset PACTUS_ENABLE_BROADCAST for read-only use."
    )


def load_config(env: Mapping[str, str], *, defaults: Mapping[str, str] | None = None) -> Config:
    """Read the settings from `env`.

    A missing PACTUS_JSONRPC_URL or PACTUS_NETWORK falls back to `defaults`
    (the published entries pass the public testnet pair) and then to the
    dev own-node defaults. A present env value always wins — an empty one
    still fails validation, it never falls through to a default.
    """
    raw_url = env.get("PACTUS_JSONRPC_URL")
    if raw_url is None:
        raw_url = (defaults or {}).get("PACTUS_JSONRPC_URL", DEFAULT_JSONRPC_URL)
    url = raw_url
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        # The URL may carry a password in its userinfo: never echo it raw.
        raise ConfigError(
            f"Invalid PACTUS_JSONRPC_URL {_safe_url(url)!r}: must be an http:// or https:// URL"
        )
    if parsed.username is not None or parsed.password is not None:
        # Never echo the URL back: it would print the password to stderr and to
        # every tool error. Credentials belong in PACTUS_AUTH_USER/PASS.
        raise ConfigError(
            "PACTUS_JSONRPC_URL must not contain credentials."
            " Use PACTUS_AUTH_USER and PACTUS_AUTH_PASS instead."
        )
    if parsed.query or parsed.fragment:
        # A JSON-RPC endpoint never needs a query or fragment; a token in
        # there would be echoed into the error messages.
        raise ConfigError(
            "PACTUS_JSONRPC_URL must not contain a query or fragment."
            " Credentials belong in PACTUS_AUTH_USER and PACTUS_AUTH_PASS."
        )

    raw_network = env.get("PACTUS_NETWORK")
    if raw_network is None:
        raw_network = (defaults or {}).get("PACTUS_NETWORK", DEFAULT_NETWORK)
    network = raw_network
    if network not in NETWORKS:
        raise ConfigError(
            f"Invalid PACTUS_NETWORK {network!r}: expected one of mainnet, testnet, localnet"
        )

    user = env.get("PACTUS_AUTH_USER")
    password = env.get("PACTUS_AUTH_PASS")
    if (user is None) != (password is None):
        missing = "PACTUS_AUTH_USER" if user is None else "PACTUS_AUTH_PASS"
        raise ConfigError(f"Auth is all-or-nothing: {missing} is set but its pair is not")

    timeout_s = _positive_float(env.get("PACTUS_TIMEOUT_S"), "PACTUS_TIMEOUT_S", DEFAULT_TIMEOUT_S)
    cache_max_bytes = _positive_int(
        env.get("PACTUS_CACHE_MAX_BYTES"), "PACTUS_CACHE_MAX_BYTES", DEFAULT_CACHE_MAX_BYTES
    )

    return Config(
        jsonrpc_url=url,
        network=network,
        auth_user=user,
        auth_pass=password,
        timeout_s=timeout_s,
        cache_max_bytes=cache_max_bytes,
        broadcast_enabled=_flag(env.get("PACTUS_ENABLE_BROADCAST"), "PACTUS_ENABLE_BROADCAST"),
        mainnet_broadcast_enabled=_flag(
            env.get("PACTUS_ALLOW_MAINNET_BROADCAST"), "PACTUS_ALLOW_MAINNET_BROADCAST"
        ),
        broadcast_max_nano=_nano_cap(
            env.get("PACTUS_BROADCAST_MAX_NANOPAC"), "PACTUS_BROADCAST_MAX_NANOPAC"
        ),
        broadcast_daily_max_nano=_nano_cap(
            env.get("PACTUS_BROADCAST_DAILY_MAX_NANOPAC"), "PACTUS_BROADCAST_DAILY_MAX_NANOPAC"
        ),
        broadcast_allow_addresses=_allow_addresses(
            env.get("PACTUS_BROADCAST_ALLOW_ADDRESSES"), network
        ),
        broadcast_state_dir=_state_dir(env.get("PACTUS_BROADCAST_STATE_DIR")),
        read_rate_per_min=_read_rate(env.get("PACTUS_READ_CALLS_PER_MINUTE")),
        address_history_enabled=_on_by_default(
            env.get("PACTUS_ENABLE_ADDRESS_HISTORY"), "PACTUS_ENABLE_ADDRESS_HISTORY"
        ),
    )


def _positive_float(raw: str | None, name: str, default: float) -> float:
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"Invalid {name} {raw!r}: must be a number > 0") from None
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"Invalid {name} {raw!r}: must be a finite number > 0")
    return value


def _positive_int(raw: str | None, name: str, default: int) -> int:
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"Invalid {name} {raw!r}: must be an integer > 0") from None
    if value <= 0:
        raise ConfigError(f"Invalid {name} {raw!r}: must be an integer > 0")
    return value


def _flag(raw: str | None, name: str) -> bool:
    # Fail closed: exactly "1" enables; anything else that is set ("" "0"
    # "true") is a config error, not a silent off.
    if raw is None:
        return False
    if raw != "1":
        raise ConfigError(f"Invalid {name} {raw!r}: exactly 1 turns it on, unset keeps it off")
    return True


def _on_by_default(raw: str | None, name: str) -> bool:
    # Fail closed on typos: exactly "1" or "0"; "" "true" "off" refuse startup.
    if raw is None or raw == "1":
        return True
    if raw != "0":
        raise ConfigError(f"Invalid {name} {raw!r}: 0 turns it off, unset or 1 keeps it on")
    return False


def _nano_cap(raw: str | None, name: str) -> int | None:
    # Spending cap in nanopac (the exact wire unit; 1 PAC = 10^9
    # nanopac). Unset = off; 0, negatives and non-integers refuse startup —
    # a typo must never mean "no cap".
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(
            f"Invalid {name} {raw!r}: expected an integer nanopac amount >= 1 (unset = off)"
        ) from None
    if value < 1:
        raise ConfigError(f"Invalid {name} {value!r}: the cap must be at least 1 nanopac")
    return value


def _allow_addresses(raw: str | None, network: str) -> frozenset[str]:
    # Destination allowlist. Unset or empty = OPEN (documented); a non-empty
    # value is validated entry by entry at startup, so one typo bricks the
    # server instead of silently refusing every send.
    if raw is None or raw.strip() == "":
        return frozenset()
    # Late imports on purpose: validation imports HRP from this module.
    from mcp.server.mcpserver.exceptions import ToolError

    from pactus_chain_mcp.validation import validate_destination_address

    entries = [part.strip() for part in raw.split(",")]
    if any(part == "" for part in entries):
        raise ConfigError("Invalid PACTUS_BROADCAST_ALLOW_ADDRESSES: empty entry (no stray commas)")
    for entry in entries:
        try:
            validate_destination_address(entry, network, "allowlist entry")
        except ToolError as exc:
            raise ConfigError(f"Invalid PACTUS_BROADCAST_ALLOW_ADDRESSES entry: {exc}") from exc
    return frozenset(entries)


def _state_dir(raw: str | None) -> str:
    if raw is None:
        return DEFAULT_STATE_DIR
    value = raw.strip().rstrip("/")
    if value == "":
        raise ConfigError("Invalid PACTUS_BROADCAST_STATE_DIR: expected a non-empty directory path")
    return value


def _read_rate(raw: str | None) -> int:
    # Read rate limit: tool calls per minute; 0 = off.
    if raw is None:
        return DEFAULT_READ_RATE_PER_MIN
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(
            f"Invalid PACTUS_READ_CALLS_PER_MINUTE {raw!r}: expected an integer >= 0"
            " (0 turns the limit off)"
        ) from None
    if value < 0:
        raise ConfigError(
            f"Invalid PACTUS_READ_CALLS_PER_MINUTE {value!r}: expected an integer >= 0"
            " (0 turns the limit off)"
        )
    return value


def _safe_url(url: str) -> str:
    """The URL without anything that could be a secret: no userinfo, path, query."""
    parts = urllib.parse.urlsplit(url)
    netloc = parts.hostname or ""
    try:
        if parts.port is not None:
            netloc += f":{parts.port}"
    except ValueError:
        pass  # malformed port: drop it rather than let the raw URL into a message
    return urllib.parse.urlunsplit((parts.scheme, netloc, "", "", ""))


def load_from_os() -> Config:
    return load_config(os.environ)
