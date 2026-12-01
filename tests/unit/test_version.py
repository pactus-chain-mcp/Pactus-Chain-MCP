"""Scaffold gate test: package installs and imports."""

import pactus_chain_mcp


def test_version_is_pinned() -> None:
    assert pactus_chain_mcp.__version__ == "0.1.1"
