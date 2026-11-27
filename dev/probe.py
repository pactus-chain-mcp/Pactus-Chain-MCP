"""Live JSON-RPC probe against the localnet node.

Settles the wire-format questions the source code could not (oneof payload
shape, payload_type:0, basic_auth gating, txid format, treasury address) and
records every raw request/response pair as a fixture in dev/fixtures/.

Research script, not a build artifact. Run from the repo root:
    uv run python dev/probe.py --sender <funded-account-addr>
    uv run python dev/probe.py --auth-experiment            # basic_auth 401/200 pair

Standard library only. Its own ed25519 (RFC 8032) and bech32m (BIP-350)
implementations are self-tested against RFC vectors and a live validator
key pair before any network call is made.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(REPO_ROOT, "dev", "fixtures")
IMAGE = "pactus/pactus@sha256:bb50150a3f2771c80159108d714110bb8fa8e354099b9f27acdc641ce169700f"

# ed25519 (RFC 8032), pure Python: throwaway keys for the verify_message
# fixture; RFC vectors + unit tests pin it.

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_POINT = tuple[int, int, int, int]
_ZERO_POINT: _POINT = (0, 1, 1, 0)


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _point_add(p: _POINT, q: _POINT) -> _POINT:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * t1 * t2 * _D % _P
    d = 2 * z1 * z2 % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _point_mul(p: _POINT, e: int) -> _POINT:
    q = _ZERO_POINT
    while e > 0:
        if e & 1:
            q = _point_add(q, p)
        p = _point_add(p, p)
        e >>= 1
    return q


def _point_compress(p: _POINT) -> bytes:
    x, y, z, _ = p
    zinv = _inv(z)
    x, y = x * zinv % _P, y * zinv % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _point_decompress(s: bytes) -> _POINT:
    if len(s) != 32:
        raise ValueError("point must be 32 bytes")
    sign = s[31] >> 7
    y = int.from_bytes(s, "little") & ((1 << 255) - 1)
    if y >= _P:
        raise ValueError("y coordinate out of range")
    x2 = (y * y - 1) * _inv(_D * y * y + 1) % _P
    if x2 == 0:
        if sign:
            raise ValueError("x=0 with sign bit set")
        return (0, y, 1, 0)
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if x % 2 != sign:
        x = _P - x
    if (x * x - x2) % _P != 0:
        raise ValueError("invalid point")
    return (x, y, 1, x * y % _P)


def _basepoint() -> _POINT:
    y = 4 * _inv(5) % _P
    x2 = (y * y - 1) * _inv(_D * y * y + 1) % _P
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if x % 2 == 1:
        x = _P - x
    return (x, y, 1, x * y % _P)


_BASEPOINT = _basepoint()


def _clamped(prefix: bytes) -> int:
    a = bytearray(prefix)
    a[0] &= 248
    a[31] &= 127
    a[31] |= 64
    return int.from_bytes(a, "little")


def ed25519_public(seed: bytes) -> bytes:
    h = hashlib.sha512(seed).digest()
    return _point_compress(_point_mul(_BASEPOINT, _clamped(h[:32])))


def ed25519_sign(seed: bytes, msg: bytes) -> bytes:
    h = hashlib.sha512(seed).digest()
    a = _clamped(h[:32])
    prefix = h[32:]
    pub = ed25519_public(seed)
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % _L
    r_enc = _point_compress(_point_mul(_BASEPOINT, r))
    k = int.from_bytes(hashlib.sha512(r_enc + pub + msg).digest(), "little") % _L
    s = (r + k * a) % _L
    return r_enc + s.to_bytes(32, "little")


def ed25519_verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
    if len(sig) != 64 or len(pub) != 32:
        return False
    s_val = int.from_bytes(sig[32:], "little")
    if s_val >= _L:
        return False
    try:
        r = _point_decompress(sig[:32])
        p = _point_decompress(pub)
    except ValueError:
        return False
    k = int.from_bytes(hashlib.sha512(sig[:32] + pub + msg).digest(), "little") % _L
    left = _point_compress(_point_mul(_BASEPOINT, s_val))
    right = _point_compress(_point_add(r, _point_mul(p, k)))
    return left == right


def _self_test_ed25519() -> None:
    # RFC 8032 section 7.1, tests 1-3.
    cases = [
        (
            "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
            b"",
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901"
            "555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
        ),
        (
            "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
            "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
            b"\x72",
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69"
            "da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
        ),
        (
            "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
            "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
            bytes.fromhex("af82"),
            "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3"
            "ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
        ),
    ]
    for seed_hex, pub_hex, msg, sig_hex in cases:
        seed = bytes.fromhex(seed_hex)
        pub = bytes.fromhex(pub_hex)
        assert ed25519_public(seed) == pub, "ed25519 public key mismatch"
        assert ed25519_sign(seed, msg).hex() == sig_hex, "ed25519 signature mismatch"
        assert ed25519_verify(pub, msg, bytes.fromhex(sig_hex))


# bech32m (BIP-350): Pactus encodes [type byte + payload] with HRP pc/tpc
# (addresses) and public/tpublic, secret/tsecret (keys).

_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BIP350_CONST = 0x2BC830A3
_GEN = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]


def _polymod(values: list[int]) -> int:
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= _GEN[i] if (top >> i) & 1 else 0
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def bech32m_encode(hrp: str, data5: list[int]) -> str:
    checksum = _polymod(_hrp_expand(hrp) + data5 + [0] * 6) ^ _BIP350_CONST
    out = [hrp + "1"]
    for d in data5:
        out.append(_CHARSET[d])
    for i in range(5, -1, -1):
        out.append(_CHARSET[(checksum >> (5 * i)) & 31])
    return "".join(out)


def bech32m_decode(s: str) -> tuple[str, list[int]]:
    s = s.lower() if s.isupper() else s
    if "1" not in s:
        raise ValueError("missing separator")
    hrp, data = s.rsplit("1", 1)
    data5 = [_CHARSET.index(c) for c in data]
    if len(data5) < 6 or len(hrp) == 0 or len(s) > 1023:
        raise ValueError("invalid length")
    if _polymod(_hrp_expand(hrp) + data5) != _BIP350_CONST:
        raise ValueError("checksum mismatch")
    return hrp, data5[:-6]


def _convertbits(data: list[int], frombits: int, tobits: int, pad: bool) -> list[int]:
    acc = 0
    bits = 0
    ret: list[int] = []
    maxv = (1 << tobits) - 1
    max_acc = (1 << (frombits + tobits - 1)) - 1
    for value in data:
        if value < 0 or value >> frombits:
            raise ValueError("invalid digit")
        acc = ((acc << frombits) | value) & max_acc
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad and bits:
        ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        raise ValueError("invalid padding")
    return ret


def _bech32m_bytes(s: str) -> tuple[str, list[int]]:
    """Decode to (hrp, 5-bit data including the Pactus type byte)."""
    return bech32m_decode(s)


def _bech32m_from_bytes(hrp: str, payload: bytes) -> str:
    return bech32m_encode(hrp, _convertbits(list(payload), 8, 5, True))


def _from_be32m(s: str) -> bytes:
    _, data5 = _bech32m_bytes(s)
    return bytes(_convertbits(data5, 5, 8, False))


# Pactus key/address derivation (crypto/address.go): a 1-byte address type
# plus RIPEMD160 of BLAKE2b-256 of the pubkey, bech32m-encoded with HRP.

ADDR_TREASURY = 0
ADDR_VALIDATOR = 1
ADDR_ED25519 = 3


def pactus_hash256(b: bytes) -> bytes:
    return hashlib.blake2b(b, digest_size=32).digest()


def pactus_hash160(b: bytes) -> bytes:
    return hashlib.new("ripemd160", b).digest()


# Pactus "WithType" encoding (util/bech32m): the type byte is its own
# leading 5-bit group, not part of the base256->base32 bit stream.


def _with_type_encode(hrp: str, type_byte: int, payload: bytes) -> str:
    return bech32m_encode(hrp, [type_byte] + _convertbits(list(payload), 8, 5, True))


def _with_type_decode(s: str) -> tuple[str, int, bytes]:
    hrp, data5 = _bech32m_bytes(s)
    if len(data5) < 1:
        raise ValueError("missing type byte")
    return hrp, data5[0], bytes(_convertbits(data5[1:], 5, 8, False))


def address_from_pubkey(pub32: bytes, addr_type: int, hrp: str) -> str:
    return _with_type_encode(hrp, addr_type, pactus_hash160(pactus_hash256(pub32)))


def pubkey_string(pub32: bytes, hrp: str, sig_type: int = ADDR_ED25519) -> str:
    return _with_type_encode(_pubkey_hrp(hrp), sig_type, pub32)


def pubkey_from_string(s: str) -> tuple[str, int, bytes]:
    return _with_type_decode(s)


def _pubkey_hrp(hrp: str) -> str:
    # crypto/crypto.go: pc->public, tpc->tpublic.
    if hrp == "tpc":
        return "tpublic"
    if hrp == "pc":
        return "public"
    raise ValueError(f"unknown address HRP: {hrp!r}")


def _self_test_pactus_encoding(hrp: str, known_pub: str, known_addr: str) -> None:
    _, sig_type, pub32 = pubkey_from_string(known_pub)
    addr_type = ADDR_VALIDATOR if sig_type == 1 else ADDR_ED25519
    got = address_from_pubkey(pub32, addr_type, hrp)
    if got != known_addr:
        raise AssertionError(f"pactus encoding check failed: {got} != {known_addr}")


# A real localnet validator pair (committee info), pins the whole chain:
# bech32m + blake2b + ripemd160 + type byte + HRP.
KNOWN_VALIDATOR_PUB = (
    "tpublic1p4ym85gsuy352ke8lj0vgx2rlpgq7ttwvvw6lh02d75ynvz7qw025j8vncaufvkfyw8cu5geexzamuxz0nm2j"
    "ksqt48kufmjmqme9rwtt9z3k255yj9kdmg7uwha5fqr7hav2zcna3ndn5qupwcs8k5cydc2hstsq"
)
KNOWN_VALIDATOR_ADDR = "tpc1pa0mexnrtz2aqtnnw6kkuzvlqhjhmwnlvttm7hf"

# ---------------------------------------------------------------------------
# JSON-RPC client and fixture writer
# ---------------------------------------------------------------------------


def rpc_call(
    url: str,
    method: str,
    params: dict[str, object],
    timeout: float = 15.0,
    auth: str | None = None,
) -> tuple[int, object]:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers={"content-type": "application/json"})
    if auth is not None:
        req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


class Probe:
    def __init__(self, url: str, hrp: str) -> None:
        self.url = url
        self.hrp = hrp
        self.node_version = "unknown"
        self.seq = 0

    def call(self, method: str, params: dict[str, object], name: str, note: str = "") -> object:
        self.seq += 1
        status, body = rpc_call(self.url, method, params)
        result: object
        if isinstance(body, dict) and "result" in body and not body.get("error"):
            result = body["result"]
            if isinstance(result, dict):
                agent = result.get("agent") or result.get("moniker")
                if isinstance(agent, str):
                    self.node_version = agent
        else:
            result = None
        self.record(f"{self.seq:02d}-{name}", method, params, status, body, note)
        return result

    def record(
        self,
        name: str,
        method: str,
        params: dict[str, object],
        status: int,
        body: object,
        note: str = "",
    ) -> None:
        os.makedirs(FIXTURES, exist_ok=True)
        fixture = {
            "name": name,
            "url": self.url,
            "node_version": self.node_version,
            "request": {"method": method, "params": params},
            "response": {"http_status": status, "body": body},
            "note": note,
        }
        path = os.path.join(FIXTURES, f"{name}.json")
        # LF line endings: fixtures are tracked data, byte-identical on every platform
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(fixture, f, indent=2)
        print(f"{name}: HTTP {status}")

    def record_raw(
        self, name: str, request: object, status: int, body: object, note: str = ""
    ) -> None:
        os.makedirs(FIXTURES, exist_ok=True)
        fixture = {
            "name": name,
            "url": self.url,
            "node_version": self.node_version,
            "request": request,
            "response": {"http_status": status, "body": body},
            "note": note,
        }
        path = os.path.join(FIXTURES, f"{name}.json")
        # LF line endings: fixtures are tracked data, byte-identical on every
        # platform (no CRLF translation on Windows).
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(fixture, f, indent=2)
        print(f"{name}: HTTP {status}")


def get_txids_from_block(block: object) -> list[str]:
    if not isinstance(block, dict):
        return []
    txs = block.get("txs")
    ids: list[str] = []
    if isinstance(txs, list):
        for t in txs:
            if isinstance(t, dict) and isinstance(t.get("id"), str):
                ids.append(t["id"])
    return ids


# ---------------------------------------------------------------------------
# Wallet transfer (pool submission) via the node image's CLI
# ---------------------------------------------------------------------------


def redact(text: str, password: str) -> str:
    """Remove the wallet password from any captured output (fixtures/logs)."""
    return text.replace(password, "[password]")


def wallet_send_transfer(sender: str, receiver: str, amount: str, memo: str) -> tuple[int, str]:
    # The running node holds the default wallet's SQLite DB open, and the
    # CLI's WAL pragma fails with SQLITE_BUSY against it, so send from a
    # throwaway copy of the wallet and delete it afterwards.
    with open(os.path.join(REPO_ROOT, "local", "wallet-password-net1.txt"), encoding="utf-8") as f:
        password = f.read().strip()
    inner = (
        "rm -rf /pactus/wallets/probe_wallet && "
        "cp -r /pactus/wallets/default_wallet /pactus/wallets/probe_wallet && "
        f"pactus-wallet send transfer {sender} {receiver} {amount} "
        f"-p {password} --no-confirm --memo {memo} "
        f"--path /pactus/wallets/probe_wallet --servers 127.0.0.1:50051 --timeout 20; "
        "rc=$?; rm -rf /pactus/wallets/probe_wallet; exit $rc"
    )
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network",
        f"container:{socket.gethostname()}",
        "-v",
        f"{os.path.join(REPO_ROOT, 'local', 'net1')}:/pactus",
        IMAGE,
        "sh",
        "-c",
        inner,
    ]
    # The wallet CLI takes the password only via argv; the container is
    # ephemeral (--rm), loopback-only, and the password is throwaway localnet.
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        # Never print the exception: its .cmd carries the password in argv.
        print("wallet send transfer: TIMED OUT (120 s), command aborted, no output captured")
        return 124, "wallet send timed out"

    out = redact(proc.stdout.strip(), password) + "\n" + redact(proc.stderr.strip(), password)
    print(f"wallet send transfer: rc={proc.returncode} out={out!r}")
    return proc.returncode, out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default="http://127.0.0.1:8545")
    ap.add_argument("--hrp", default="tpc", help="address HRP of the probed network")
    ap.add_argument(
        "--sender", required=True, help="funded account address that the localnet wallet signs for"
    )
    ap.add_argument("--no-wallet", action="store_true", help="skip the pool transfer")
    ap.add_argument(
        "--auth-experiment",
        action="store_true",
        help="run the basic_auth 401/200 pair instead of the full probe",
    )
    ap.add_argument("--auth", default=None, help='basic auth "user:password" for --auth-experiment')
    args = ap.parse_args()

    _self_test_ed25519()
    _self_test_pactus_encoding(args.hrp, KNOWN_VALIDATOR_PUB, KNOWN_VALIDATOR_ADDR)
    print("self tests passed (ed25519 RFC vectors, pubkey->address)")

    probe = Probe(args.url, args.hrp)

    if args.auth_experiment:
        if not args.auth:
            print("--auth-experiment needs --auth USER:PASS")
            return 2
        user, _, password = args.auth.partition(":")
        probe.call(
            "pactus.network.ping",
            {},
            "auth-no-header",
            "basic_auth set on node; call WITHOUT Authorization header",
        )
        status_wrong, body_wrong = rpc_call(
            args.url, "pactus.network.ping", {}, auth=f"{user}:WRONG-{password}"
        )
        probe.record_raw(
            "auth-wrong-header",
            {"method": "pactus.network.ping", "params": {}, "auth": f"{user}:***"},
            status_wrong,
            body_wrong,
            "basic_auth set on node; wrong password (redacted)",
        )
        status_ok, body_ok = rpc_call(args.url, "pactus.network.ping", {}, auth=args.auth)
        probe.record_raw(
            "auth-with-header",
            {"method": "pactus.network.ping", "params": {}, "auth": f"{user}:***"},
            status_ok,
            body_ok,
            "basic_auth set on node; correct credentials (redacted)",
        )
        return 0

    # -- network --
    probe.call("pactus.network.ping", {}, "ping")
    probe.call("pactus.network.get_node_info", {}, "get_node_info")
    probe.call("pactus.network.get_network_info", {}, "get_network_info")
    probe.call("pactus.network.list_peers", {"include_disconnected": False}, "list_peers-connected")
    probe.call("pactus.network.list_peers", {"include_disconnected": True}, "list_peers-all")

    # -- chain info --
    info = probe.call("pactus.blockchain.get_blockchain_info", {}, "get_blockchain_info")
    height = 0
    if isinstance(info, dict):
        h = info.get("last_block_height")
        if isinstance(h, int):
            height = h

    # -- early blocks at all three verbosity levels (oneof shape lives in v2) --
    for h in (1, 2, 3, 5):
        probe.call("pactus.blockchain.get_block", {"height": h, "verbosity": 0}, f"block-{h}-v0")
        probe.call("pactus.blockchain.get_block", {"height": h, "verbosity": 1}, f"block-{h}-v1")
    v2block = probe.call(
        "pactus.blockchain.get_block",
        {"height": 2, "verbosity": 2},
        "block-2-v2",
        "first block with full payloads: oneof shape",
    )
    probe.call("pactus.blockchain.get_block", {"height": 3, "verbosity": 2}, "block-3-v2")
    probe.call("pactus.blockchain.get_block", {"height": 5, "verbosity": 2}, "block-5-v2")

    # -- hash/height round trip --
    bh = probe.call("pactus.blockchain.get_block_hash", {"height": 1}, "get_block_hash")
    if isinstance(bh, dict) and isinstance(bh.get("hash"), str):
        probe.call("pactus.blockchain.get_block_height", {"hash": bh["hash"]}, "get_block_height")

    # -- committee / validators --
    probe.call("pactus.blockchain.get_committee_info", {}, "get_committee_info")
    probe.call("pactus.blockchain.get_validator_addresses", {}, "get_validator_addresses")
    probe.call("pactus.blockchain.get_validator", {"address": args.sender}, "get_validator")
    probe.call(
        "pactus.blockchain.get_validator_by_number", {"number": 1}, "get_validator_by_number"
    )

    # -- accounts --
    probe.call("pactus.blockchain.get_account", {"address": args.sender}, "get_account-sender")
    probe.call(
        "pactus.blockchain.get_account",
        {"address": "0" * 42},
        "get_account-treasury",
        "treasury = the 42-zero string (crypto/address.go treasuryAddressString)",
    )
    stray_seed = bytes(range(32))
    stray_pub = ed25519_public(stray_seed)
    stray_addr = address_from_pubkey(stray_pub, ADDR_ED25519, args.hrp)
    # separate deterministic seed: never used by this probe, so the account
    # is genuinely absent even on repeat runs (stray_addr gets funded)
    absent_seed = bytes(range(1, 33))
    absent_pub = ed25519_public(absent_seed)
    absent_addr = address_from_pubkey(absent_pub, ADDR_ED25519, args.hrp)
    probe.call(
        "pactus.blockchain.get_account",
        {"address": absent_addr},
        "get_account-absent",
        "fresh key, never funded: expect NotFound",
    )

    # -- a historical tx (bond/sortition from an early block) --
    txid = None
    for candidate in (v2block,):
        ids = get_txids_from_block(candidate)
        if ids:
            txid = ids[0]
            break
    if txid is None and isinstance(v2block, dict):
        probe.record(
            "get_transaction-skip",
            "pactus.transaction.get_transaction",
            {},
            0,
            "no tx in early blocks; using the probe transfer instead",
            "skipped",
        )
    if txid is not None:
        probe.call(
            "pactus.transaction.get_transaction",
            {"id": txid, "verbosity": 1},
            "get_transaction-early-v1",
        )
        probe.call(
            "pactus.transaction.get_transaction",
            {"id": txid, "verbosity": 2},
            "get_transaction-early-v2",
            "oneof payload of a bonded early tx",
        )

    # -- pool before the probe transfer --
    probe.call("pactus.blockchain.get_tx_pool_content", {"payload_type": 0}, "pool-before-pt0")

    # -- fees / raw transfer / check / decode --
    probe.call(
        "pactus.transaction.calculate_fee",
        {"amount": 1_000_000_000, "payload_type": 1, "fixed_amount": False},
        "calculate_fee",
    )
    # Transfer receivers must be account addresses (validator addresses are
    # rejected), so the throwaway ed25519 key doubles as the receiver.
    raw_params = {
        "sender": args.sender,
        "receiver": stray_addr,
        "amount": 1_000_000_000,
        "fee": 10_000_000,
        "lock_time": max(height, 1),
        "memo": "pactus-mcp-probe-unsigned",
    }
    raw = probe.call(
        "pactus.transaction.get_raw_transfer_transaction",
        raw_params,
        "get_raw_transfer_transaction",
    )
    raw_hex = raw.get("raw_transaction") if isinstance(raw, dict) else None
    if isinstance(raw_hex, str):
        probe.call(
            "pactus.transaction.check_transaction",
            {"raw_transaction": raw_hex},
            "check_transaction-unsigned",
            "unsigned raw: validity + error text",
        )
        probe.call(
            "pactus.transaction.decode_raw_transaction",
            {"raw_transaction": raw_hex},
            "decode_raw_transaction",
        )
    probe.call(
        "pactus.transaction.check_transaction",
        {"raw_transaction": "zz"},
        "check_transaction-badhex",
        "malformed input: hex refusal",
    )
    probe.call(
        "pactus.transaction.check_transaction",
        {"raw_transaction": "00"},
        "check_transaction-badcbor",
        "malformed input: CBOR refusal",
    )

    # -- submit a real transfer to the pool via the wallet CLI --
    memo = "pactus-mcp-probe"
    if not args.no_wallet:
        rc, out = wallet_send_transfer(args.sender, stray_addr, "1", memo)
        probe.record_raw(
            "wallet-send-transfer",
            {
                "command": f"pactus-wallet send transfer {args.sender} {stray_addr} 1 "
                "-p [password] --no-confirm --memo " + memo,
                "note": "sent from a throwaway copy of the wallet (the node holds "
                "the original DB locked); password redacted, passed via argv",
            },
            rc,
            out,
            "pool submission; tx identified by its memo",
        )
        time.sleep(1.5)
        probe.call(
            "pactus.blockchain.get_tx_pool_content",
            {"payload_type": 0},
            "pool-after-pt0",
            "right after submit: expect the memo'd transfer",
        )
        probe.call(
            "pactus.blockchain.get_tx_pool_content",
            {"payload_type": 1},
            "pool-after-pt1",
            "payload_type=1 (TRANSFER only)",
        )
        probe.call(
            "pactus.blockchain.get_tx_pool_content",
            {"payload_type": 2},
            "pool-after-pt2",
            "payload_type=2 (BOND only)",
        )

    # -- find our tx in the pool, then wait for it to commit --
    pool_txid: str | None = None
    status, body = rpc_call(args.url, "pactus.blockchain.get_tx_pool_content", {"payload_type": 0})
    if status == 200 and isinstance(body, dict):
        result = body.get("result")
        if isinstance(result, dict):
            txs = result.get("txs")
            if isinstance(txs, list):
                for t in txs:
                    if (
                        isinstance(t, dict)
                        and isinstance(t.get("memo"), str)
                        and t["memo"] == memo
                        and isinstance(t.get("id"), str)
                    ):
                        pool_txid = t["id"]
                        break
    if pool_txid is not None:
        print(f"probe tx in pool: {pool_txid}")
        deadline = time.monotonic() + 90
        committed = False
        while time.monotonic() < deadline:
            # Verbosity 1 returns the full tx plus confirmed/confirmations;
            # verbosity 2 returns only block_height/block_time (v1.17.0).
            st, b = rpc_call(
                args.url, "pactus.transaction.get_transaction", {"id": pool_txid, "verbosity": 1}
            )
            if st == 200 and isinstance(b, dict) and "result" in b:
                res = b["result"]
                if isinstance(res, dict) and res.get("transaction") is not None:
                    probe.record(
                        "get_transaction-probe-v1",
                        "pactus.transaction.get_transaction",
                        {"id": pool_txid, "verbosity": 1},
                        st,
                        b,
                        "committed probe transfer: full oneof payload + confirmations",
                    )
                    bh_val = res.get("block_height") or res.get("blockHeight")
                    if isinstance(bh_val, int):
                        probe.call(
                            "pactus.blockchain.get_block",
                            {"height": bh_val, "verbosity": 2},
                            "block-with-probe-tx-v2",
                            "oneof shape inside a block with our transfer",
                        )
                    committed = True
                    break
            time.sleep(2)
        if not committed:
            probe.record_raw(
                "get_transaction-probe-v1",
                {
                    "method": "pactus.transaction.get_transaction",
                    "params": {"id": pool_txid, "verbosity": 1},
                },
                0,
                "not committed within 90s",
                "timed out",
            )
    else:
        probe.record_raw(
            "get_transaction-probe-v1",
            {"method": "pactus.transaction.get_transaction", "params": {"memo": memo}},
            0,
            "transfer not found in pool (send failed?)",
            "see wallet-send-transfer fixture",
        )

    # -- verify_message with a fresh throwaway ed25519 key (no wallet involved) --
    vseed = bytes.fromhex("00" * 31 + "01")
    vpub32 = ed25519_public(vseed)
    vmsg = b"pactus-mcp-probe-message"
    vsig = ed25519_sign(vseed, vmsg)
    assert ed25519_verify(vpub32, vmsg, vsig)
    vpub_str = pubkey_string(vpub32, args.hrp)
    vaddr = address_from_pubkey(vpub32, ADDR_ED25519, args.hrp)
    probe.call(
        "pactus.utils.verify_message",
        {"message": vmsg.decode(), "signature": vsig.hex(), "public_key": vpub_str},
        "verify_message-valid",
        f"fresh ed25519 key (address {vaddr}); raw-message signature per wallet.go SignMessage",
    )
    bad_sig = bytearray(vsig)
    bad_sig[0] ^= 1
    probe.call(
        "pactus.utils.verify_message",
        {"message": vmsg.decode(), "signature": bytes(bad_sig).hex(), "public_key": vpub_str},
        "verify_message-badsig",
        "one flipped signature bit: expect is_valid=false",
    )
    probe.call(
        "pactus.utils.verify_message",
        {"message": "x", "signature": "zz", "public_key": "tpc1bad"},
        "verify_message-badin",
        "malformed inputs: expect InvalidArgument error",
    )

    print(f"\ndone: {probe.seq} fixtures in {FIXTURES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
