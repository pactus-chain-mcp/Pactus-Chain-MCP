"""Abuse tests for the pre-start config gate (dev/node/config_check.py).

The gate is a security control: it
must accept exactly the hardened config and refuse every unhardened variant.
Each bad case is fed via stdin and must exit non-zero; the good cases exit 0.
The gate must also bind its sha256 to the exact bytes it validated.
"""

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).parent.parent.parent / "dev" / "node" / "config_check.py"

GOOD = """
[grpc]
  enable = true
  enable_wallet = false
  listen = '127.0.0.1:50051'
  basic_auth = ''

[jsonrpc]
  enable = true
  listen = '127.0.0.1:8545'
  origins = []

[http]
  enable = false
  listen = '127.0.0.1:8080'
  base_path = '/http'
  enable_cors = false

[html]
  enable = false
  listen = '127.0.0.1:0'
  enable_pprof = false

[network]
  network_key = 'k0123456789'
  public_addr = ''
  listen_addrs = []
  bootstrap_addrs = []
  max_connections = 16
  enable_udp = true
  enable_nat_service = false
  enable_upnp = false
  enable_relay = false
  enable_relay_service = false
  enable_mdns = true
  enable_metrics = false
  force_private_network = true

[wallet]
  lock_mode = true

[zeromq]
  zmqpubblockinfo = 'tcp://127.0.0.1:28332'
"""

# The frozen testnet profile: same shape, the five profile-dependent values
# swapped (the reference config-net2.hardened.toml).
TESTNET = (
    GOOD.replace("'127.0.0.1:50051'", "'127.0.0.1:15051'")
    .replace("'127.0.0.1:8545'", "'127.0.0.1:18545'")
    .replace("max_connections = 16", "max_connections = 64")
    .replace("enable_udp = true", "enable_udp = false")
    .replace("enable_mdns = true", "enable_mdns = false")
    .replace("force_private_network = true", "force_private_network = false")
    .replace("enable_relay = false", "enable_relay = true")
)


def run_check(config: str, *args: str) -> subprocess.CompletedProcess[str]:
    # Byte-exact stdin: the gate hashes the exact bytes it validated, so the
    # test must pipe the very bytes it asserts on — a text-mode pipe would
    # translate line endings on some platforms and change those bytes.
    proc = subprocess.run(
        [sys.executable, str(CHECK), *args],
        input=config.encode("utf-8"),
        capture_output=True,
        timeout=30,
    )
    return subprocess.CompletedProcess(
        proc.args,
        proc.returncode,
        proc.stdout.decode("utf-8"),
        proc.stderr.decode("utf-8", "replace"),
    )


@pytest.mark.parametrize(
    ("case", "config"),
    [
        ("wallet service enabled", GOOD.replace("enable_wallet = false", "enable_wallet = true")),
        ("grpc on all interfaces", GOOD.replace("'127.0.0.1:50051'", "'[::]:50051'")),
        ("jsonrpc on all interfaces", GOOD.replace("'127.0.0.1:8545'", "'[::]:8545'")),
        ("jsonrpc on wrong port", GOOD.replace("'127.0.0.1:8545'", "'127.0.0.1:9999'")),
        ("empty host binds all interfaces", GOOD.replace("'127.0.0.1:8545'", "':8545'")),
        ("specific public ip", GOOD.replace("'127.0.0.1:8545'", "'10.0.0.1:8545'")),
        ("expanded ipv6 unspecified", GOOD.replace("'127.0.0.1:8545'", "'[0:0:0:0:0:0:0:0]:8545'")),
        ("hostname bind", GOOD.replace("'127.0.0.1:8545'", "'localhost:8545'")),
        ("cors origins wildcard", GOOD.replace("origins = []", "origins = ['*']")),
        ("http api enabled", GOOD.replace("[http]\n  enable = false", "[http]\n  enable = true")),
        ("html enabled", GOOD.replace("[html]\n  enable = false", "[html]\n  enable = true")),
        ("pprof enabled", GOOD.replace("enable_pprof = false", "enable_pprof = true")),
        ("p2p listening", GOOD.replace("listen_addrs = []", "listen_addrs = ['127.0.0.1:21888']")),
        (
            "bootstrap peers configured",
            GOOD.replace("bootstrap_addrs = []", "bootstrap_addrs = ['x@10.0.0.5:21888']"),
        ),
        ("upnp enabled", GOOD.replace("enable_upnp = false", "enable_upnp = true")),
        (
            "relay service enabled",
            GOOD.replace("enable_relay_service = false", "enable_relay_service = true"),
        ),
        (
            "relay enabled without override",
            GOOD.replace("enable_relay = false", "enable_relay = true"),
        ),
        ("zmq on 0.0.0.0", GOOD.replace("'tcp://127.0.0.1:28332'", "'tcp://0.0.0.0:28332'")),
        ("zmq on remote host", GOOD.replace("'tcp://127.0.0.1:28332'", "'tcp://10.0.0.5:28332'")),
        (
            "zmq on bracketed v6 all-interfaces",
            GOOD.replace("'tcp://127.0.0.1:28332'", "'tcp://[::]:28332'"),
        ),
        (
            "zmq on public ipv6",
            GOOD.replace("'tcp://127.0.0.1:28332'", "'tcp://[2001:db8::1]:28332'"),
        ),
        (
            "udp scheme public bind",
            GOOD.replace("'tcp://127.0.0.1:28332'", "'udp://0.0.0.0:21888'"),
        ),
        (
            "dns multiaddr in listen_addrs",
            GOOD.replace(
                "listen_addrs = []", "listen_addrs = ['/dns4/node.example.com/tcp/21888']"
            ),
        ),
        ("bare ipv6 unspecified", GOOD.replace("'127.0.0.1:8545'", "'::'")),
        ("address-like garbage", GOOD.replace("'127.0.0.1:8545'", "'weird://x:8545'")),
        ("disabled http still has public listen", GOOD.replace("'127.0.0.1:8080'", "'[::]:8080'")),
        (
            "network section missing",
            GOOD.replace(
                "[network]\n  network_key = 'k0123456789'\n  public_addr = ''\n"
                "  listen_addrs = []\n  bootstrap_addrs = []\n",
                "",
            ),
        ),
        ("malformed toml", "[grpc\n  enable = true"),
        (
            "unknown key in network",
            GOOD.replace("enable_mdns = true", "enable_mdns = true\n  enable_foo = true"),
        ),
        (
            "unknown key in grpc",
            GOOD.replace("basic_auth = ''", "basic_auth = ''\n  tls_cert = '/x'"),
        ),
        ("exposure flag flipped", GOOD.replace("enable_metrics = false", "enable_metrics = true")),
        ("public address set", GOOD.replace("public_addr = ''", "public_addr = '203.0.113.7'")),
        ("network key missing", GOOD.replace("network_key = 'k0123456789'\n", "")),
        ("network key empty", GOOD.replace("network_key = 'k0123456789'", "network_key = ''")),
        (
            # A new section with a numeric port defeats the string-only
            # address sweep; the pinned section list must catch it.
            "unknown section",
            GOOD + "\n[rogue]\n  enable = true\n  port = 1234\n",
        ),
        (
            # A flag added to a known non-strict section (e.g. a wallet
            # toggle) is drift too: the key allowlist covers every section.
            "unknown key in non-strict section",
            GOOD + "\n[wallet]\n  lock_mode = true\n  rogue = true\n",
        ),
        # Python coerces 0 == False; the gate must not accept an int for a bool.
        ("int in place of bool", GOOD.replace("enable_wallet = false", "enable_wallet = 0")),
        # html.listen is NOT value-pinned, so only the sweep can catch this:
        # whitespace padding must not dodge the anchored address forms.
        ("whitespace-padded public bind", GOOD.replace("'127.0.0.1:0'", "' 0.0.0.0:28332'")),
        ("wallet lock mode off", GOOD.replace("lock_mode = true", "lock_mode = false")),
        (
            "unknown nested key",
            GOOD + "\n[sync]\n  moniker = 'x'\n  firewall = { banned_nets = [],"
            " rate_limit = { block_topic = 1, rogue = 2 } }\n",
        ),
        (
            # A table nested one level below a known subtable is drift too.
            "unexpected nested table",
            GOOD + "\n[sync]\n  moniker = 'x'\n  firewall = { banned_nets = [],"
            " rate_limit = { block_topic = 1, rogue_sub = { x = 1 } } }\n",
        ),
    ],
)
def test_unhardened_config_is_refused(case: str, config: str) -> None:
    proc = run_check(config)
    assert proc.returncode == 1, f"{case}: expected refusal, got exit 0: {proc.stdout}"
    assert "FAILED" in proc.stdout, f"{case}: refusal message missing: {proc.stdout}"


def test_hardened_localnet_config_accepted() -> None:
    proc = run_check(GOOD)
    assert proc.returncode == 0, proc.stdout
    assert "OK" in proc.stdout


# The gate prints exactly `CONFIG_SHA256=<64 hex>`; a text-mode pipe appends the
# platform line ending (CRLF on Windows), so one trailing `\r` is tolerated. The
# anchors still refuse a padded or extended line.
_HASH_LINE_RE = re.compile(r"^CONFIG_SHA256=([0-9a-f]{64})\r?$", re.MULTILINE)


def test_hash_binds_to_exact_stdin_bytes() -> None:
    proc = run_check(GOOD)
    match = _HASH_LINE_RE.search(proc.stdout)
    assert match, f"hash line missing from: {proc.stdout}"
    assert match.group(1) == hashlib.sha256(GOOD.encode()).hexdigest()


def test_hash_line_regex_survives_crlf_line_endings() -> None:
    # The Windows case: a text pipe delivers CRLF. Normalize to LF first so the
    # simulation is identical on every platform, then apply CRLF.
    proc = run_check(GOOD)
    lf = proc.stdout.replace("\r\n", "\n").replace("\r", "\n")
    crlf = lf.replace("\n", "\r\n")
    match = _HASH_LINE_RE.search(crlf)
    assert match, f"hash line missing from CRLF output: {crlf!r}"
    assert match.group(1) == hashlib.sha256(GOOD.encode()).hexdigest()


def test_hash_line_regex_refuses_padded_or_extended_line() -> None:
    # The anchors must still refuse a line that is not exactly the hash, under
    # either line ending: a trailing character, a 65th hex digit, or a pad.
    digest = "0" * 64
    for line in (
        f"CONFIG_SHA256={digest}X",
        f"CONFIG_SHA256={digest}0",
        f" CONFIG_SHA256={digest}",
    ):
        assert _HASH_LINE_RE.search(line + "\n") is None, line
        assert _HASH_LINE_RE.search(line + "\r\n") is None, line


def test_ipv6_loopback_listen_accepted() -> None:
    config = GOOD.replace("'127.0.0.1:0'", "'[::1]:0'")
    proc = run_check(config)
    assert proc.returncode == 0, f"::1 is loopback and must pass: {proc.stdout}"


def test_bare_ipv6_loopback_accepted() -> None:
    config = GOOD.replace("'127.0.0.1:0'", "'::1'")
    proc = run_check(config)
    assert proc.returncode == 0, f"bare ::1 is loopback and must pass: {proc.stdout}"


@pytest.mark.parametrize(
    ("file", "args"),
    [
        ("config-net1.hardened.toml", ()),
        (
            "config-net2.hardened.toml",
            ("--jsonrpc-port", "18545", "--grpc-port", "15051", "--allow-relay"),
        ),
    ],
)
def test_shipped_hardened_configs_pass(file: str, args: tuple[str, ...]) -> None:
    """The tracked reference configs must pass the gate — config drift ships checked."""
    path = Path(__file__).parent.parent.parent / "dev" / "node" / file
    proc = run_check(path.read_text(), *args)
    assert proc.returncode == 0, f"{file} must pass its own gate: {proc.stdout}"


def test_hardened_testnet_config_accepted_with_overrides() -> None:
    proc = run_check(TESTNET, "--jsonrpc-port", "18545", "--grpc-port", "15051", "--allow-relay")
    assert proc.returncode == 0, proc.stdout


def test_testnet_config_rejected_without_overrides() -> None:
    config = GOOD.replace("'127.0.0.1:50051'", "'127.0.0.1:15051'").replace(
        "'127.0.0.1:8545'", "'127.0.0.1:18545'"
    )
    proc = run_check(config, "--allow-relay")
    assert proc.returncode == 1, "testnet ports + localnet profile must not pass --allow-relay"


def test_localnet_values_rejected_under_testnet_profile() -> None:
    proc = run_check(GOOD, "--allow-relay")
    assert proc.returncode == 1, "localnet profile flags must not pass under --allow-relay"
    assert "FAILED" in proc.stdout


def test_basic_auth_value_accepted() -> None:
    # the operator may set basic_auth; the gate must not
    # pin its value (it carries a password hash — never in the gate or tests).
    config = GOOD.replace(
        "basic_auth = ''", "basic_auth = 'probeuser:$2a$10$abcdefghijklmnopqrstuv'"
    )
    proc = run_check(config)
    assert proc.returncode == 0, proc.stdout


def test_missing_flag_value_is_refused() -> None:
    proc = run_check(GOOD, "--jsonrpc-port")
    assert proc.returncode != 0, "a flag without a value must not be treated as a default"


def test_non_strict_section_free_value_accepted() -> None:
    # Keys outside the five service sections are allowlisted, not value-
    # pinned: a known key may carry a policy-legal value (retention >= 10).
    config = GOOD + "\n[store]\n  path = 'data'\n  retention_days = 360\n"
    proc = run_check(config)
    assert proc.returncode == 0, proc.stdout
