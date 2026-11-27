"""Publish gate: the built artifacts must not carry dev, tests, hooks, keys
or local state, and the wheel metadata must carry the full exact pin set.

Runs `uv build` into a temp dir: no Docker, no registry contact. The scan
functions are importable so the mutation proofs (planted .env, tampered
bundle manifest) run against the same patterns as this gate.
"""

from __future__ import annotations

import contextlib
import fnmatch
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest
from test_no_local_work_refs import load_local_layer, scan_artifact_text

REPO = Path(__file__).parent.parent.parent

# The full exact pin set the wheel metadata must carry: the direct deps plus
# the transitive pins that moved into metadata so pip, uvx and uv sync all
# resolve the identical set.
EXPECTED_PINS = {
    "anyio==4.15.1",
    "click==8.5.0",
    "httpx2==2.16.0",
    "mcp==2.3.0",
    "mypy-extensions==1.1.0",
    "pydantic==2.14.2",
    "python-multipart==0.0.32",
    "typing-inspection==0.4.4",
}

# A shipped path component equal to one of these is a violation: machine
# local, dev and test content, and the files a leak would expose. The
# machine-specific folder names ride the local layer (never shipped).
FORBIDDEN_COMPONENTS = frozenset(
    {
        ".env",
        "local",
        "dev",
        "tests",
        ".githooks",
        "Makefile",
        "dist",
    }
)


def _forbidden_components() -> frozenset[str]:
    local = load_local_layer()
    extra = frozenset(local["forbidden_components"]) if local else frozenset()
    return FORBIDDEN_COMPONENTS | extra


# Secret file shapes, matched against the full name or any component.
FORBIDDEN_GLOBS = ("*.pem", "*.key", "id_rsa*")


def scan_names(names: list[str]) -> list[str]:
    """Every shipped name that violates the gate, with the matching rule."""
    components = _forbidden_components()
    bad: list[str] = []
    for name in names:
        parts = [p for p in name.split("/") if p]
        if any(p in components for p in parts):
            bad.append(f"{name} (forbidden component)")
            continue
        if any(fnmatch.fnmatch(part, pat) for part in parts for pat in FORBIDDEN_GLOBS):
            bad.append(f"{name} (forbidden glob)")
            continue
        if any(fnmatch.fnmatch(name, pat) for pat in FORBIDDEN_GLOBS):
            bad.append(f"{name} (forbidden glob)")
    return bad


def _sdist_names(sdist: Path) -> list[str]:
    with tarfile.open(sdist) as tf:
        return [m.name for m in tf.getmembers()]


def _wheel_names(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as zf:
        return zf.namelist()


@pytest.fixture(scope="module")
def artifacts(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    out = tmp_path_factory.mktemp("artifacts")
    proc = subprocess.run(
        ["uv", "build", "--sdist", "--wheel", "--out-dir", str(out)],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"uv build failed:\n{proc.stderr}"
    # .tar.gz's Path.suffix is .gz — match on the full name instead.
    sdist = next(p for p in out.iterdir() if p.name.endswith(".tar.gz"))
    wheel = next(p for p in out.iterdir() if p.name.endswith(".whl"))
    return sdist, wheel


def test_sdist_carries_no_forbidden_content(artifacts: tuple[Path, Path]) -> None:
    sdist, _ = artifacts
    bad = scan_names(_sdist_names(sdist))
    assert bad == [], "forbidden content in the sdist:\n" + "\n".join(bad)


def test_wheel_carries_no_forbidden_content(artifacts: tuple[Path, Path]) -> None:
    _, wheel = artifacts
    bad = scan_names(_wheel_names(wheel))
    assert bad == [], "forbidden content in the wheel:\n" + "\n".join(bad)


def test_sdist_carries_the_consumer_files(artifacts: tuple[Path, Path]) -> None:
    sdist, _ = artifacts
    names = _sdist_names(sdist)
    required = (
        "pyproject.toml",
        "uv.lock",
        "LICENSE",
        "README.md",
        "docs/windows.md",
        "docs/tools.md",
        "docs/sending-and-mainnet.md",
        "docs/security.md",
        "docs/own-node.md",
        "docs/develop.md",
        "docs/agents.md",
        "src/pactus_chain_mcp/__init__.py",
        "src/pactus_chain_mcp/server.py",
        "src/pactus_chain_mcp/readonly.py",
        "src/pactus_chain_mcp/config.py",
    )
    for req in required:
        assert any(fnmatch.fnmatch(n, f"*/{req}") or n == req for n in names), (
            f"{req} missing from the sdist"
        )


SDIST_ALLOWED = (
    "PKG-INFO",
    "pyproject.toml",
    "uv.lock",
    "LICENSE",
    "README.md",
    ".env.example",
    ".gitattributes",
    ".gitignore",
    "docs/*.md",
    "src/pactus_chain_mcp/*.py",
)


def sdist_outsiders(names: list[str]) -> list[str]:
    """Members outside the allowlist: any stray file in the tree (a tool's
    log, a local note) is refused, not just the names someone listed."""
    rels = [n.split("/", 1)[1] for n in names if "/" in n]
    return [r for r in rels if not any(fnmatch.fnmatch(r, pat) for pat in SDIST_ALLOWED)]


def test_sdist_carries_only_the_allowlist(artifacts: tuple[Path, Path]) -> None:
    sdist, _ = artifacts
    with tarfile.open(sdist) as tf:
        files = [m.name for m in tf.getmembers() if m.isfile()]
    assert sdist_outsiders(files) == []


def test_sdist_allowlist_refuses_a_stray_file() -> None:
    names = [
        "pactus_chain_mcp-0.1.0/README.md",
        "pactus_chain_mcp-0.1.0/.cache/session.log",
        "pactus_chain_mcp-0.1.0/notes.txt",
    ]
    assert sdist_outsiders(names) == [".cache/session.log", "notes.txt"]


def test_wheel_metadata_carries_the_full_exact_pin_set(artifacts: tuple[Path, Path]) -> None:
    _, wheel = artifacts
    with zipfile.ZipFile(wheel) as zf:
        meta = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
        text = zf.read(meta).decode()
    pins = {
        line.split(":", 1)[1].strip()
        for line in text.splitlines()
        if line.startswith("Requires-Dist:")
    }
    assert pins == EXPECTED_PINS, (
        "wheel metadata pins drifted:\nmissing="
        f"{sorted(EXPECTED_PINS - pins)}\nextra={sorted(pins - EXPECTED_PINS)}"
    )


def test_scan_names_discriminates() -> None:
    # The gate must be able to fail: planted names are caught and named.
    bad = scan_names(
        [
            "pactus_chain_mcp-0.1.0/.env",
            "pactus_chain_mcp-0.1.0/dev/node/start_localnet.sh",
            "pactus_chain_mcp-0.1.0/local/net1/config.toml",
            "pactus_chain_mcp-0.1.0/local/local-work-patterns.json",
            "pactus_chain_mcp-0.1.0/id_rsa.pub",
            "pactus_chain_mcp-0.1.0/key.pem",
            "pactus_chain_mcp-0.1.0/Makefile",
            "pactus_chain_mcp-0.1.0/tests/unit/test_x.py",
            "pactus_chain_mcp-0.1.0/.githooks/pre-commit",
            "pactus_chain_mcp-0.1.0/dist/pactus_chain_mcp-0.1.0.tar.gz",
        ]
    )
    assert len(bad) == 10, bad
    # The machine-specific leak paths are caught by the local layer on this
    # machine; the local/local-work-patterns.json plant above is caught by
    # the shipped layer everywhere.
    local = load_local_layer()
    if local is not None:
        local_bad = scan_names(
            [f"pactus_chain_mcp-0.1.0/{c}" for c in local["forbidden_components"]]
        )
        assert len(local_bad) == len(local["forbidden_components"]), local_bad
    clean = scan_names(
        [
            "pactus_chain_mcp-0.1.0/pyproject.toml",
            "pactus_chain_mcp-0.1.0/src/pactus_chain_mcp/server.py",
            "pactus_chain_mcp-0.1.0.dist-info/METADATA",
        ]
    )
    assert clean == []


def _build_script_path() -> Path:
    return REPO / "dev" / "mcpb" / "build_bundle.py"


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("bundle")
    proc = subprocess.run(
        [sys.executable, str(_build_script_path()), "--out", str(out)],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"bundle build failed:\n{proc.stderr}"
    return next(out.glob("*.mcpb"))


def test_bundle_manifest_is_byte_identical_to_the_repo(bundle: Path) -> None:
    """The built bundle's pyproject.toml and uv.lock must be the repo's
    bytes: a single source of truth, no hand-copied manifest drift."""
    mismatches: list[Any] = []
    with zipfile.ZipFile(bundle) as zf:
        names = zf.namelist()
        for member in ("pyproject.toml", "uv.lock"):
            shipped = zf.read(member)
            source = (REPO / member).read_bytes()
            if shipped != source:
                mismatches.append(member)
    assert mismatches == [], f"bundle manifest drift (not byte-identical): {mismatches}"
    assert scan_names(names) == [], "bundle carries a forbidden name"


def test_artifact_contents_carry_no_internal_refs(
    artifacts: tuple[Path, Path], bundle: Path
) -> None:
    """The built artifacts' CONTENTS (wheel metadata, sdist text, .mcpb
    manifest/README/pyproject/src) pass the reference scan. uv.lock members
    are exempt: third-party index data (upload times, package hashes)."""
    sdist, wheel = artifacts
    hits: list[str] = []
    with zipfile.ZipFile(wheel) as zf:
        for member in zf.namelist():
            if member.endswith(("METADATA", "entry_points.txt")):
                hits.extend(scan_artifact_text(member, zf.read(member).decode()))
    with tarfile.open(sdist) as tf:
        for m in tf.getmembers():
            if not m.isfile() or m.name.endswith("uv.lock"):
                continue
            f = tf.extractfile(m)
            if f is None:
                continue
            with contextlib.suppress(UnicodeDecodeError):
                hits.extend(scan_artifact_text(m.name, f.read().decode()))
    with zipfile.ZipFile(bundle) as zf:
        for member in zf.namelist():
            if member.endswith("uv.lock"):
                continue
            with contextlib.suppress(UnicodeDecodeError):
                hits.extend(scan_artifact_text(member, zf.read(member).decode()))
    assert hits == [], "internal refs in artifact contents:\n" + "\n".join(hits)
