"""Pre-start config check: fail closed if a node config.toml is not hardened.

Reads the TOML from stdin (fed by `docker run ... cat /pactus/config.toml`, so the
check always sees the container's authoritative view of the 9p mount) and, on
success, prints `CONFIG_SHA256=<hex>` of the exact bytes validated; the start
script re-verifies that hash inside the node container before the daemon launches,
so the gated bytes are the bytes the node reads.

Strict sections (grpc, jsonrpc, http, html, network): every key must be a KNOWN
key and every pinned value must match the frozen hardened reference for the
selected profile (localnet by default, testnet with --allow-relay). Unknown keys
are refused, so a non-enumerated exposure flag or added section key cannot pass.
Two per-node/operator exceptions: grpc.basic_auth (any value)
and network.network_key (any non-empty value — per-node identity).

Every section's KEY SET is pinned to the frozen v1.17.0 references, so an added
flag or section cannot pass unreviewed; in the five service sections the pinned
VALUES are checked too (with the two documented per-node exceptions). Every string
value anywhere is swept — any bind address whose host is not verifiably loopback
is refused, and any address-LIKE string the gate cannot parse is refused too
(fail closed), so a new scheme, a hostname, or a bracketed IPv6 cannot slip
through undetected.
"""

import argparse
import hashlib
import ipaddress
import re
import sys
import tomllib

_SCHEME_RE = re.compile(r"^(?:tcp|udp)://(?P<host>\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]+)(?::\d+)?$")
_MULTIADDR_RE = re.compile(r"^/(?:ip[46]|dns4|tcp|udp)/(?P<host>[^/]+)")
_HOSTPORT_RE = re.compile(r"^(?P<host>\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]*):\d+$")
_ADDRESSLIKE_PREFIXES = ("/ip4/", "/ip6/", "/dns4/", "/tcp/", "/udp/")
_BRACKETED_V6_RE = re.compile(r"^\[[0-9a-fA-F:]+\](?::\d+)?$")


def looks_address_like(value: str) -> bool:
    """Heuristic: does this string intend to be a bind address of some form?"""
    return (
        "://" in value
        or value.startswith(_ADDRESSLIKE_PREFIXES)
        or _BRACKETED_V6_RE.match(value) is not None
        or re.fullmatch(r":\d+", value) is not None
    )


def bind_host(value: str) -> str | None:
    """Host part of a known bind-address form, or None if the form is unknown."""
    try:
        ipaddress.ip_address(value)
        return value
    except ValueError:
        pass
    for regex in (_SCHEME_RE, _MULTIADDR_RE, _HOSTPORT_RE):
        match = regex.match(value)
        if match:
            return match.group("host")
    return None


def bad_addresses(cfg: dict[str, object]) -> list[str]:
    """Every bind address in the config whose host is not verifiably loopback."""
    bad: list[str] = []

    def walk(node: object, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}.{key}" if path else str(key))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")
        elif isinstance(node, str):
            value = node.strip()  # padded binds must not dodge the anchored forms
            host = bind_host(value)
            if host is None:
                if looks_address_like(value):
                    bad.append(
                        f"{path}={node!r}: address-like value not parseable, cannot verify loopback"
                    )
                return
            try:
                ip = ipaddress.ip_address(host.strip("[]"))
            except ValueError:
                bad.append(f"{path}={node!r}: host {host!r} is not an IP, cannot verify loopback")
                return
            if not ip.is_loopback:
                bad.append(f"{path}={node!r}: non-loopback bind address")

    walk(cfg, "")
    return bad


def main() -> None:
    parser = argparse.ArgumentParser(description="Pre-start node config check (fail closed).")
    parser.add_argument("--jsonrpc-port", type=int, default=8545)
    parser.add_argument("--grpc-port", type=int, default=50051)
    parser.add_argument(
        "--allow-relay",
        action="store_true",
        help="testnet joins via relays; localnet must keep enable_relay=false",
    )
    args = parser.parse_args()

    # Network profile flags differ between the frozen localnet and testnet
    # references; --allow-relay selects testnet, as before.
    network_profile = {
        "localnet": {
            "enable_udp": True,
            "enable_mdns": True,
            "force_private_network": True,
            "max_connections": 16,
            "enable_relay": False,
        },
        "testnet": {
            "enable_udp": False,
            "enable_mdns": False,
            "force_private_network": False,
            "max_connections": 64,
            "enable_relay": True,
        },
    }["testnet" if args.allow_relay else "localnet"]

    required: dict[str, dict[str, object]] = {
        "grpc": {"enable": True, "enable_wallet": False, "listen": f"127.0.0.1:{args.grpc_port}"},
        "jsonrpc": {
            "enable": True,
            "listen": f"127.0.0.1:{args.jsonrpc_port}",
            "origins": [],
        },
        "http": {"enable": False, "enable_cors": False, "listen": "127.0.0.1:8080"},
        "html": {"enable": False, "enable_pprof": False},
        "network": {
            "listen_addrs": [],
            "bootstrap_addrs": [],
            "public_addr": "",
            "enable_metrics": False,
            "enable_nat_service": False,
            "enable_upnp": False,
            "enable_relay_service": False,
            **network_profile,
        },
        "wallet": {"lock_mode": True},
    }
    # v1.17.0 key set of the hardened references; any other key is
    # drift and refused. Keys outside `required` vary per node/operator (basic
    # auth, base_path, html.listen, network_key) but are still sweep-checked.
    known_keys: dict[str, set[str]] = {
        "grpc": {"basic_auth", "enable", "enable_wallet", "listen"},
        "html": {"enable", "enable_pprof", "listen"},
        "http": {"base_path", "enable", "enable_cors", "listen"},
        "jsonrpc": {"enable", "listen", "origins"},
        "logger": {
            "colorful",
            "compress",
            "filename",
            "levels",
            "max_backups",
            "max_size",
            "rotate_log_after_days",
            "targets",
        },
        "network": {
            "bootstrap_addrs",
            "enable_mdns",
            "enable_metrics",
            "enable_nat_service",
            "enable_relay",
            "enable_relay_service",
            "enable_udp",
            "enable_upnp",
            "force_private_network",
            "listen_addrs",
            "max_connections",
            "network_key",
            "public_addr",
        },
        "node": {"reward_addresses"},
        "store": {"path", "retention_days"},
        "sync": {"firewall", "moniker", "session_timeout"},
        "tx_pool": {"fee", "max_size"},
        "wallet": {"lock_mode"},
        "zeromq": {
            "zmqpubanchorinfo",
            "zmqpubblockinfo",
            "zmqpubhwm",
            "zmqpubrawblock",
            "zmqpubrawtx",
            "zmqpubtxinfo",
        },
    }
    # Subtable key sets of the frozen reference (all other values are scalars
    # or lists); paths are section-qualified.
    subtable_keys: dict[str, set[str]] = {
        "logger.levels": {
            "_consensus",
            "_firewall",
            "_grpc",
            "_html",
            "_http",
            "_jsonrpc",
            "_network",
            "_pool",
            "_state",
            "_sync",
            "_zmq",
            "default",
        },
        "sync.firewall": {"banned_nets", "rate_limit"},
        "sync.firewall.rate_limit": {"block_topic", "consensus_topic", "transaction_topic"},
        "tx_pool.fee": {"daily_limit", "fixed_fee", "unit_price"},
    }
    raw = sys.stdin.buffer.read()
    try:
        cfg = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        print(f"config check FAILED: malformed TOML ({exc})")
        sys.exit(1)

    errors: list[str] = []

    def check_nested(section: str, node: dict[str, object], path: str) -> None:
        full = f"{section}.{path}" if path else section
        allowed = subtable_keys.get(full)
        for key, value in node.items():
            if allowed is not None and key not in allowed:
                errors.append(f"{full}.{key}: unknown key in hardened section")
            if isinstance(value, dict):
                child = f"{full}.{key}"
                if child in subtable_keys:
                    check_nested(section, value, f"{path}.{key}" if path else key)
                else:
                    errors.append(f"{child}: unexpected subtable (config drift)")

    for section, raw_section in cfg.items():
        if section not in known_keys:
            errors.append(f"[{section}]: unknown section (a node upgrade must be re-gated)")
            continue
        if not isinstance(raw_section, dict):
            errors.append(f"[{section}]: section is not a table")
            continue
        for key in raw_section:
            if key not in known_keys[section]:
                errors.append(f"{section}.{key}: unknown key in hardened section")
        check_nested(section, raw_section, "")
    for section, values in required.items():
        raw_section = cfg.get(section)
        section_map: dict[str, object] = raw_section if isinstance(raw_section, dict) else {}
        for key, want in values.items():
            got = section_map.get(key)
            if key not in section_map:
                errors.append(f"{section}.{key}: missing (want {want!r})")
            elif type(got) is not type(want) or got != want:
                errors.append(f"{section}.{key}: want {want!r}, got {got!r}")
        if section == "network":
            network_key = section_map.get("network_key")
            if not isinstance(network_key, str) or not network_key:
                errors.append(f"network.network_key: must be a non-empty key, got {network_key!r}")
    errors += bad_addresses(cfg)

    if errors:
        print("config check FAILED:")
        for err in errors:
            print(f"  {err}")
        sys.exit(1)
    digest = hashlib.sha256(raw).hexdigest()
    print(f"config check OK: hardened values verified (jsonrpc 127.0.0.1:{args.jsonrpc_port})")
    print(f"CONFIG_SHA256={digest}")


if __name__ == "__main__":
    main()
