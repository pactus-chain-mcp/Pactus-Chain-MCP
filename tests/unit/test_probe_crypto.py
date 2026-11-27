"""Unit tests for dev/probe.py's self-contained crypto (ed25519, bech32m,
Pactus address derivation).

The probe trusts its own implementations for the verify_message fixture, so
they must be pinned here: RFC 8032 test vectors for ed25519, BIP-350
behaviour for bech32m, and a real localnet validator key pair for the
Pactus address derivation (bech32m + BLAKE2b-256 + RIPEMD160 + type byte).
"""

import importlib.util
import io
import subprocess
from pathlib import Path
from typing import Any

import pytest

PROBE = Path(__file__).parent.parent.parent / "dev" / "probe.py"


@pytest.fixture(scope="module")
def probe() -> Any:
    spec = importlib.util.spec_from_file_location("probe", PROBE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ed25519_rfc8032_vectors(probe: Any) -> None:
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
        assert probe.ed25519_public(seed) == pub
        assert probe.ed25519_sign(seed, msg).hex() == sig_hex
        assert probe.ed25519_verify(pub, msg, bytes.fromhex(sig_hex))


@pytest.mark.parametrize(
    "mutate",
    ["flip_signature_byte", "change_message", "truncated", "oversized", "bad_public_key"],
)
def test_ed25519_rejects_bad_input(probe: Any, mutate: str) -> None:
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    pub = probe.ed25519_public(seed)
    sig = probe.ed25519_sign(seed, b"attack at dawn")
    if mutate == "flip_signature_byte":
        s = bytearray(sig)
        s[0] ^= 1
        assert not probe.ed25519_verify(pub, b"attack at dawn", bytes(s))
    elif mutate == "change_message":
        assert not probe.ed25519_verify(pub, b"attack at dusk", sig)
    elif mutate == "truncated":
        assert not probe.ed25519_verify(pub, b"attack at dawn", sig[:63])
    elif mutate == "oversized":
        assert not probe.ed25519_verify(pub, b"attack at dawn", sig + b"\x00")
    elif mutate == "bad_public_key":
        assert not probe.ed25519_verify(b"\x00" * 32, b"attack at dawn", sig)


def test_bech32m_roundtrip_and_rejection(probe: Any) -> None:
    payload = bytes(range(21))
    encoded = probe._bech32m_from_bytes("tpc", payload)
    assert encoded.startswith("tpc1")
    decoded = bytes(probe._from_be32m(encoded))
    assert decoded == payload
    # Uppercase input is accepted (BIP-350 case-insensitivity).
    assert bytes(probe._from_be32m(encoded.upper())) == payload
    # A flipped character breaks the bech32m checksum and must be refused.
    bad = encoded[:-1] + ("q" if encoded[-1] != "q" else "p")
    with pytest.raises(ValueError):
        probe._from_be32m(bad)


def test_pactus_validator_address_from_live_keypair(probe: Any) -> None:
    _, sig_type, pub32 = probe.pubkey_from_string(probe.KNOWN_VALIDATOR_PUB)
    assert sig_type == probe.ADDR_VALIDATOR
    addr = probe.address_from_pubkey(pub32, probe.ADDR_VALIDATOR, "tpc")
    assert addr == probe.KNOWN_VALIDATOR_ADDR


def test_pactus_ed25519_account_address_shape(probe: Any) -> None:
    pub32 = probe.ed25519_public(bytes(range(32)))
    addr = probe.address_from_pubkey(pub32, probe.ADDR_ED25519, "tpc")
    hrp, addr_type, raw = probe._with_type_decode(addr)
    assert hrp == "tpc"
    assert addr_type == probe.ADDR_ED25519
    assert len(raw) == 20


def test_pubkey_string_roundtrip(probe: Any) -> None:
    pub32 = probe.ed25519_public(bytes(range(32)))
    s = probe.pubkey_string(pub32, "tpc")
    assert s.startswith("tpublic1")
    hrp, sig_type, back = probe.pubkey_from_string(s)
    assert hrp == "tpublic"
    assert sig_type == probe.ADDR_ED25519
    assert back == pub32


def test_redact_removes_password_from_captured_output(probe: Any) -> None:
    sentinel = "hunter2-sentinel"
    blob = f"send failed: -p {sentinel} (path /pactus/wallets/probe_wallet)"
    out = probe.redact(blob, sentinel)
    assert sentinel not in out
    assert "[password]" in out
    assert "probe_wallet" in out  # everything else is untouched


def _stub_wallet_env(probe: Any, monkeypatch: Any, sentinel: str, run_fake: Any) -> None:
    real_open = open

    def fake_open(path: str, *args: Any, **kwargs: Any) -> Any:
        if str(path).endswith("wallet-password-net1.txt"):
            return io.StringIO(sentinel)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(probe, "open", fake_open, raising=False)
    monkeypatch.setattr(probe.subprocess, "run", run_fake)


def test_wallet_send_timeout_never_prints_argv(probe: Any, monkeypatch: Any, capsys: Any) -> None:
    sentinel = "hunter2-sentinel"

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=120)

    _stub_wallet_env(probe, monkeypatch, sentinel, fake_run)
    rc, out = probe.wallet_send_transfer("sender", "receiver", "1", "memo")
    captured = capsys.readouterr()
    assert rc == 124
    assert sentinel not in captured.out + captured.err + out
    assert "TIMED OUT" in captured.out


def test_wallet_send_success_output_is_redacted_for_fixture(
    probe: Any, monkeypatch: Any, capsys: Any
) -> None:
    # The returned `out` is exactly what main() writes into the fixture file,
    # so a clean return value proves the fixture path is clean.
    sentinel = "hunter2-sentinel"

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=f"Transaction Details: -p {sentinel}\n",
            stderr=f"warning: {sentinel}",
        )

    _stub_wallet_env(probe, monkeypatch, sentinel, fake_run)
    rc, out = probe.wallet_send_transfer("sender", "receiver", "1", "memo")
    captured = capsys.readouterr()
    assert rc == 0
    assert sentinel not in out
    assert "[password]" in out
    assert sentinel not in captured.out + captured.err
