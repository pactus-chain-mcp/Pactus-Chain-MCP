"""Concurrent load: 20 parallel calls on one stdio
stream against the real node — single-flight cache, no deadlock, no torn
frames. All requests go out before any response is read, exactly as a real
MCP client load-tests.
"""

from __future__ import annotations

from typing import Any

import pytest
from conftest import StdioSession

pytestmark = pytest.mark.integration


def test_twenty_parallel_chain_info(server: StdioSession) -> None:
    results = server.call_concurrent([("get_chain_info", None)] * 20)
    assert len(results) == 20
    heights = [r["last_block_height"] for r in results]
    # 15 s block time, sub-second batch: at most one new block inside the
    # window (and the 5 s chain-info TTL keeps the rest identical).
    assert max(heights) - min(heights) <= 1, heights


def test_twenty_mixed_tools_one_height(server: StdioSession) -> None:
    # A stable height (the bootstrap block) so 20 different tools race on the
    # same data: block v0/v1/v2, hash, chain info, committee, height-by-hash.
    h2 = server.call("get_block_hash", {"height": 2})["hash"]
    calls: list[tuple[str, dict[str, Any] | None]] = []
    for _ in range(2):
        for v in (0, 1, 2):
            calls.append(("get_block", {"height": 2, "verbosity": v}))
    for _ in range(4):
        calls.append(("get_block_hash", {"height": 2}))
    for _ in range(4):
        calls.append(("get_chain_info", None))
    for _ in range(3):
        calls.append(("get_committee_info", None))
    for _ in range(3):
        calls.append(("get_block_height", {"hash": h2}))
    assert len(calls) == 20
    results = server.call_concurrent(calls)
    assert len(results) == 20
    assert all(r["height"] == 2 for r in results[:6])
    assert all(len(r["hash"]) == 64 for r in results[6:10])
    assert all(r["height"] == 2 for r in results[17:])
