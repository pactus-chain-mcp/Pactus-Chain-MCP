"""Basic-auth integration: the auth node (fixture
node B) answers only with credentials; the server without valid credentials
fails closed at preflight (exit 1, nothing on stdout). Forge matrix:
no header at all, wrong user, wrong password, empty password.
"""

from __future__ import annotations

import base64
import json

import pytest
from conftest import NodeSet, StdioSession, spawn_process

pytestmark = pytest.mark.integration

INITIALIZE = (
    json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "auth-refusal", "version": "0.1.0"},
            },
        }
    )
    + "\n"
)


def _refuse_before_serving(nodes: NodeSet, user: str | None, password: str | None) -> None:
    """One initialize against node B: preflight must refuse before serving.
    wait() runs BEFORE the pipe reads — read() blocks to EOF, so a
    non-refusing regression would hang the suite instead of failing it."""
    proc = spawn_process(nodes.auth.url, "localnet", user, password)
    try:
        assert proc.stdin is not None
        proc.stdin.write(INITIALIZE.encode())
        proc.stdin.flush()
        # The node gates JSON-RPC with 200 + -32098 Unauthenticated; the
        # client maps that to the credentials refusal and the server exits
        # before the first tool could serve.
        rc = proc.wait(timeout=60)
        assert rc == 1, rc
        assert proc.stdout is not None and proc.stderr is not None
        out = proc.stdout.read().decode()
        err = proc.stderr.read().decode()
        assert out.strip() == "", f"nothing may precede the refusal on stdout: {out[:200]!r}"
        assert "Cannot start" in err, err[-400:]
        # Proves the (forged) credentials reached the node and were refused,
        # not swallowed client-side.
        assert "requires credentials" in err, err[-400:]
        # Secrets discipline: the forged credentials must not reach
        # stderr in raw or Basic form.
        if password:
            assert password not in err, err[-400:]
        if user is not None and password is not None:
            basic = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
            assert basic not in err, err[-400:]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def _skip_if_no_auth_node(nodes: NodeSet) -> None:
    # Node B is fixture-owned: without Docker there is nothing to gate.
    if nodes.auth_node is None:
        pytest.skip("basic-auth tests need Docker (the auth node is fixture-owned)")


def test_auth_server_with_credentials(auth_server: StdioSession) -> None:
    # Node B is gated by basic_auth; this session started with the right pair.
    p = auth_server.call("get_chain_info")
    assert isinstance(p["last_block_height"], int) and p["last_block_height"] > 0
    info = auth_server.call("get_node_info")
    assert "untrusted_text" in info["moniker"]
    # Server-generated provenance rides along on the auth node too.
    assert info["node_url"] == auth_server.url
    assert info["network"] == "localnet"
    assert info["provenance"] == "configured endpoint"


def test_wrong_password_refused_before_serving(nodes: NodeSet) -> None:
    _skip_if_no_auth_node(nodes)
    _refuse_before_serving(nodes, "mcpuser", "definitely-not-the-password")


def test_no_credentials_refused_before_serving(nodes: NodeSet) -> None:
    # No Authorization header at all (no PACTUS_AUTH_* env).
    _skip_if_no_auth_node(nodes)
    _refuse_before_serving(nodes, None, None)


def test_wrong_user_refused_before_serving(nodes: NodeSet) -> None:
    # A fixed dummy password: the variant under test is the USER, and the
    # real per-run secret does not need to sit in the test frame.
    _skip_if_no_auth_node(nodes)
    _refuse_before_serving(nodes, "not-mcpuser", "any-password")


def test_empty_password_refused_before_serving(nodes: NodeSet) -> None:
    # An empty password is SENT (Basic mcpuser:), not dropped as "no
    # credentials" — the node still refuses the forged pair.
    _skip_if_no_auth_node(nodes)
    _refuse_before_serving(nodes, "mcpuser", "")
