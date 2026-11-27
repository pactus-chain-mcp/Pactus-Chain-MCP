"""The read rate limit: token bucket mechanics (fake clock, exact) and the
tool-layer gate over the SDK (one token per read call, cache hits included,
broadcast exempt, 0 = off)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult
from test_server import FakeClient, make_config, tool_text

from pactus_chain_mcp.rate import READ_BURST, TokenBucket
from pactus_chain_mcp.server import build_server

# --- the bucket itself (fake clock: no real-time flake) -------------------------


def test_off_never_refuses() -> None:
    bucket = TokenBucket(0, clock=lambda: 0.0)
    for _ in range(200):
        bucket.take()


def test_burst_passes_then_refusal_names_the_wait() -> None:
    bucket = TokenBucket(120, clock=lambda: 0.0)  # 2 tokens/s
    for _ in range(READ_BURST):
        bucket.take()
    # empty bucket, 120/min: the next token is 0.5 s away -> N = 1
    with pytest.raises(ToolError, match=r"Slow down: retry in 1 seconds\.$"):
        bucket.take()


def test_refill_refills_at_the_per_minute_rate() -> None:
    now = [0.0]
    bucket = TokenBucket(120, clock=lambda: now[0])
    for _ in range(READ_BURST):
        bucket.take()
    now[0] += 0.5  # one token at 2/s
    bucket.take()
    with pytest.raises(ToolError, match=r"Slow down: retry in 1 seconds\.$"):
        bucket.take()


def test_refill_never_exceeds_the_burst() -> None:
    now = [0.0]
    bucket = TokenBucket(120, clock=lambda: now[0])
    now[0] += 100.0  # a long idle would otherwise refill far past the burst
    for _ in range(READ_BURST):
        bucket.take()
    with pytest.raises(ToolError):
        bucket.take()


def test_wait_is_ceil_to_the_next_token() -> None:
    now = [0.0]
    bucket = TokenBucket(30, clock=lambda: now[0])  # 0.5 tokens/s
    for _ in range(READ_BURST):
        bucket.take()
    now[0] += 0.25  # 0.125 of a token: 1.75 s to the next -> N = 2
    with pytest.raises(ToolError, match=r"Slow down: retry in 2 seconds\.$"):
        bucket.take()


def test_sub_second_wait_still_says_one_second_minimum() -> None:
    now = [0.0]
    bucket = TokenBucket(10_000, clock=lambda: now[0])
    for _ in range(READ_BURST):
        bucket.take()
    now[0] += 0.0001
    with pytest.raises(ToolError, match=r"Slow down: retry in 1 seconds\.$"):
        bucket.take()


# --- the tool layer (one token per call, broadcast exempt) ----------------------


def _read_server(rate: int) -> Any:
    config = replace(make_config("localnet"), read_rate_per_min=rate)
    return build_server(
        config,
        client_factory=lambda c: FakeClient(chain_info={"chain_type": 2}),
        # frozen clock: the tests count exact budgets, real time would refill
        read_clock=lambda: 0.0,
    )


def _call_outcome(server: Any, tool: str, arguments: dict[str, object]) -> str:
    """The model-facing text of one call: the result JSON on success, the tool
    error text on refusal (in-process the SDK raises; over stdio the same text
    is the isError content)."""

    async def run() -> str:
        lifespan = server.settings.lifespan
        assert lifespan is not None
        async with lifespan(server) as _:
            try:
                result = await server.call_tool(tool, arguments)
                assert isinstance(result, CallToolResult)
                return tool_text(result)
            except ToolError as exc:
                return str(exc)

    return asyncio.run(run())


def test_130_rapid_calls_pass_the_burst_then_refuse() -> None:
    # The frozen clock means no refill: the burst is the whole budget. Calls
    # 2..10 are cache hits (same fake chain info) and still consume tokens.
    server = _read_server(120)
    outcomes = [_call_outcome(server, "get_chain_info", {}) for _ in range(130)]
    ok = [o for o in outcomes if not o.startswith("Error executing tool")]
    refused = [o for o in outcomes if o.startswith("Error executing tool")]
    assert len(ok) == READ_BURST
    assert len(refused) == 130 - READ_BURST
    for o in refused:
        assert o == "Error executing tool get_chain_info: Slow down: retry in 1 seconds.", o


def test_rate_off_allows_200_rapid_calls() -> None:
    server = _read_server(0)
    for _ in range(200):
        outcome = _call_outcome(server, "get_chain_info", {})
        assert not outcome.startswith("Error executing tool"), outcome


def test_broadcast_is_exempt_from_a_drained_read_bucket() -> None:
    config = replace(
        make_config("localnet"),
        read_rate_per_min=120,
        broadcast_enabled=True,
    )
    fake = FakeClient(routes={"pactus.transaction.broadcast_transaction": {"id": "ab" * 32}})
    server = build_server(config, client_factory=lambda c: fake, read_clock=lambda: 0.0)
    # drain the read bucket past the burst
    for _ in range(READ_BURST + 1):
        _call_outcome(server, "get_chain_info", {})
    refused = _call_outcome(server, "get_chain_info", {})
    assert refused == "Error executing tool get_chain_info: Slow down: retry in 1 seconds."
    # the broadcaster keeps only its own 60 s gate: a drained read bucket
    # refuses it nothing
    outcome = _call_outcome(
        server, "broadcast_transaction", {"raw_transaction": "00000000", "confirm": True}
    )
    assert not outcome.startswith("Error executing tool"), outcome
    assert json.loads(outcome) == {"id": "ab" * 32, "network": "localnet"}
    assert fake.calls[-1] == "pactus.transaction.broadcast_transaction"
