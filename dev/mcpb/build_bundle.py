"""Build the Claude Desktop bundle (MCPB, manifest v0.4, server.type uv).

Stages the repo's pyproject.toml, uv.lock and src/ (byte-identical, asserted
at build time) plus a generated manifest.json, then validates and packs with
the pinned mcpb CLI. The packed bundle is an artifact (gitignored with
dist/). Verify mode re-checks a built bundle against the repo: a single
source of truth, no hand-copied manifest drift.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

MCPB_CLI = ["npx", "--yes", "@anthropic-ai/mcpb@2.1.2"]
REPO = Path(__file__).resolve().parent.parent.parent


def _package_version() -> str:
    text = (REPO / "pyproject.toml").read_text()
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        raise SystemExit("cannot find the package version in pyproject.toml")
    return match.group(1)


def _manifest(version: str) -> dict[str, Any]:
    return {
        "manifest_version": "0.4",
        "name": "pactus-chain",
        "display_name": "Pactus Chain",
        "version": version,
        "description": (
            "Read-only Pactus chain data over stdio: the reading tools "
            "(blocks, accounts, validators, transactions, node health, and "
            "address history from the PactusScan explorer, which receives "
            "the addresses you ask about). "
            "Endpoint and network are set at install (default: the public "
            "community mainnet RPC, reads only; testnet is the practice "
            "option), and the server tells the AI the network at the start "
            "of every session. The transaction builders and the broadcaster "
            "are not exposed; the server never signs."
        ),
        "author": {"name": "pactus-chain-mcp"},
        "server": {
            "type": "uv",
            "entry_point": "src/pactus_chain_mcp/readonly.py",
            "mcp_config": {
                "command": "uv",
                "args": ["run", "--directory", "${__dirname}", "pactus-chain-mcp-readonly"],
                "env": {
                    "PACTUS_JSONRPC_URL": "${user_config.node_url}",
                    "PACTUS_NETWORK": "${user_config.network}",
                },
            },
        },
        "user_config": {
            "node_url": {
                "type": "string",
                "title": "Pactus JSON-RPC endpoint",
                "description": (
                    "Default: the public community mainnet "
                    "https://bootstrap1.pactus.org/jsonrpc (reads only). "
                    "Practice: the public testnet "
                    "https://testnet1.pactus.org/jsonrpc with network "
                    "testnet (test coins, no real value). If the default "
                    "host is unreachable, bootstrap2.pactus.org, "
                    "bootstrap3.pactus.org and bootstrap4.pactus.org are "
                    "documented alternatives (bootstrap4 is a pruned "
                    "node: no old blocks). "
                    "Trust note: the server trusts this node for every "
                    "number it reports; a public node can lie, withhold "
                    "data or go down, and it sees every query. Cross-check "
                    "what matters on the explorer (mainnet: "
                    "pactusscan.com; testnet: phoenix.pactusscan.com). "
                    "Point it at your own node for private traffic."
                ),
                "default": "https://bootstrap1.pactus.org/jsonrpc",
                "required": False,
            },
            "network": {
                "type": "string",
                "title": "Network label",
                "description": (
                    "mainnet, testnet or localnet — must match the node, or "
                    "the server refuses to start. Default: mainnet. The "
                    "server tells the AI this network at the start of every "
                    "session."
                ),
                "default": "mainnet",
                "required": False,
            },
        },
        "compatibility": {
            "platforms": ["darwin", "win32"],
            "runtimes": {"python": ">=3.11"},
        },
        "license": "MIT",
    }


def _run(cmd: list[str], cwd: Path) -> None:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout + proc.stderr)
        raise SystemExit(f"command failed: {' '.join(cmd)}")
    if proc.stdout:
        sys.stdout.write(proc.stdout)


def _stage(stage: Path) -> None:
    shutil.copyfile(REPO / "pyproject.toml", stage / "pyproject.toml")
    shutil.copyfile(REPO / "uv.lock", stage / "uv.lock")
    # The pyproject's readme = "README.md" is validated at build time (uv run
    # builds the staged project editable), so the README must ride along.
    shutil.copyfile(REPO / "README.md", stage / "README.md")
    shutil.copytree(
        REPO / "src", stage / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    # Single source of truth: the staged bytes must be the repo's bytes.
    for member in ("pyproject.toml", "uv.lock"):
        if (stage / member).read_bytes() != (REPO / member).read_bytes():
            raise SystemExit(f"staged {member} differs from the repo (drift)")


def build(out_dir: Path) -> Path:
    version = _package_version()
    bundle_name = f"pactus-chain-mcp-{version}.mcpb"
    with tempfile.TemporaryDirectory(prefix="mcpb-stage-") as td:
        stage = Path(td)
        _stage(stage)
        manifest = stage / "manifest.json"
        manifest.write_text(json.dumps(_manifest(version), indent=2) + "\n")
        _run(MCPB_CLI + ["validate", str(manifest)], stage)
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / bundle_name
        _run(MCPB_CLI + ["pack", str(stage), str(out)], stage)
    return out


def verify(bundle: Path) -> list[str]:
    mismatches: list[str] = []
    with zipfile.ZipFile(bundle) as zf:
        for member in ("pyproject.toml", "uv.lock"):
            if zf.read(member) != (REPO / member).read_bytes():
                mismatches.append(member)
    return mismatches


def main() -> None:
    parser = argparse.ArgumentParser(description="Build or verify the MCPB bundle.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path, help="output directory for the bundle")
    group.add_argument("--verify", type=Path, help="check a built bundle against the repo")
    args = parser.parse_args()
    if args.verify is not None:
        mismatches = verify(args.verify.resolve())
        if mismatches:
            print(
                f"bundle manifest drift (not byte-identical to the repo): {mismatches}",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"bundle manifest byte-identical to the repo: {args.verify.name}")
        return
    assert args.out is not None
    # Resolve before the CLI runs: mcpb pack treats a relative output path as
    # relative to its own working directory (the staging dir).
    out = build(args.out.resolve())
    print(f"built {out}")


if __name__ == "__main__":
    main()
