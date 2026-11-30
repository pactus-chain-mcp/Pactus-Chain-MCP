"""Cache TTL, LRU eviction, finality window, single-flight."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from pactus_chain_mcp import cache
from pactus_chain_mcp.cache import (
    M_BLOCK,
    M_BLOCK_HEIGHT,
    M_CHAIN_INFO,
    Cache,
    SingleFlight,
    Store,
    in_finality_window,
)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeClient:
    """Counts calls; returns canned results per method."""

    def __init__(
        self, results: dict[str, dict[str, Any]] | None = None, delay: float = 0.0
    ) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.results = results or {}
        self.delay = delay

    async def post(
        self, method: str, params: dict[str, Any] | None = None, *, retry: bool = True
    ) -> dict[str, Any]:
        self.calls.append((method, dict(params or {})))
        if self.delay:
            await asyncio.sleep(self.delay)
        if method in self.results:
            return self.results[method]
        return {}


# --- Cache primitives -------------------------------------------------------


def test_ttl_expiry() -> None:
    clock = FakeClock()
    c = Cache(1024, clock=clock)
    c.set("k", {"a": 1}, ttl=5.0)
    assert c.get("k") == {"a": 1}
    clock.now += 4.9
    assert c.get("k") == {"a": 1}
    clock.now += 0.1
    assert c.get("k") is None


def test_forever_never_expires() -> None:
    clock = FakeClock()
    c = Cache(1024, clock=clock)
    c.set("k", {"a": 1}, ttl=cache.FOREVER)
    clock.now += 10 * 365 * 24 * 3600
    assert c.get("k") == {"a": 1}


def test_lru_eviction_order() -> None:
    # Each entry serializes to ~106 bytes; the budget fits exactly three.
    c = Cache(400)
    c.set("a", {"a": "x" * 100}, ttl=cache.FOREVER)
    c.set("b", {"b": "x" * 100}, ttl=cache.FOREVER)
    c.set("c", {"c": "x" * 100}, ttl=cache.FOREVER)
    assert len(c._entries) == 3
    c.set("d", {"d": "x" * 100}, ttl=cache.FOREVER)
    assert c.get("a") is None  # least recently used
    assert c.get("b") is not None
    c.get("b")  # touch b -> a and c are candidates, c is now oldest
    c.set("e", {"e": "x" * 100}, ttl=cache.FOREVER)
    assert c.get("c") is None
    assert c.get("b") is not None
    assert c.used_bytes <= 400


def test_overwrite_frees_old_size() -> None:
    c = Cache(300)
    c.set("k", {"v": "x" * 200}, ttl=cache.FOREVER)
    c.set("k", {"v": "y" * 20}, ttl=cache.FOREVER)
    assert c.used_bytes < 100


def test_evict_blocks_below_pruning_height() -> None:
    c = Cache(10_000)
    # Production key shape: (height, hash, verbosity). A block now holds up to
    # two entries (v0 and v1); pruning must evict both, not just one.
    c.set(("block", 5, "h5", 0), {"h": 5, "v": 0}, ttl=cache.FOREVER, height=5)
    c.set(("block", 5, "h5", 1), {"h": 5, "v": 1}, ttl=cache.FOREVER, height=5)
    c.set(("block", 10, "h10", 1), {"h": 10}, ttl=cache.FOREVER, height=10)
    c.set(("block", 15, "h15", 0), {"h": 15}, ttl=cache.FOREVER, height=15)
    c.set("chain_info", {}, ttl=5.0)  # no height: never evicted by pruning
    c.evict_blocks_below(10)
    assert c.get(("block", 5, "h5", 0)) is None
    assert c.get(("block", 5, "h5", 1)) is None  # both verbosity entries of a pruned height
    assert c.get(("block", 10, "h10", 1)) is not None  # "below" is strictly <
    assert c.get(("block", 15, "h15", 0)) is not None
    assert c.get("chain_info") is not None


# --- Finality window (policy) ----------------------------------------------


def chain_info(last: int, pruning: int | None = None) -> dict[str, Any]:
    info: dict[str, Any] = {"last_block_height": last}
    if pruning is not None:
        info["pruning_height"] = pruning
    return info


@pytest.mark.parametrize(
    ("height", "info", "expected"),
    [
        (99, chain_info(100), True),  # committed, not the latest
        (100, chain_info(100), False),  # the very latest height is excluded
        (101, chain_info(100), False),  # above chain tip
        (59, chain_info(100, pruning=60), False),  # pruned
        (60, chain_info(100, pruning=60), False),  # the block AT pruning_height is gone too
        (61, chain_info(100, pruning=60), True),  # first kept block
        (61, {"last_block_height": 100, "pruning_height": True}, True),  # bool is not a height
    ],
)
def test_in_finality_window(height: int, info: dict[str, Any], expected: bool) -> None:
    assert in_finality_window(height, info) is expected


def test_window_rejects_bad_chain_info() -> None:
    assert in_finality_window(1, {}) is False
    assert in_finality_window(1, {"last_block_height": "ten"}) is False


# --- SingleFlight ------------------------------------------------------------


def test_single_flight_collapses_parallel_loads() -> None:
    async def main() -> int:
        flight = SingleFlight()
        calls = 0

        async def loader() -> int:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            return calls

        results = await asyncio.gather(
            flight.do("k", loader), flight.do("k", loader), flight.do("k", loader)
        )
        assert calls == 1
        assert all(r == 1 for r in results)
        return calls

    asyncio.run(main())


def test_single_flight_error_releases_the_key() -> None:
    async def main() -> None:
        flight = SingleFlight()

        async def boom() -> int:
            raise RuntimeError("nope")

        with pytest.raises(RuntimeError):
            await flight.do("k", boom)
        # A later load must not be stuck on the dead flight.

        async def ok() -> int:
            return 7

        assert await flight.do("k", ok) == 7

    asyncio.run(main())


# --- Store policy -------------------------------------------------------------


def test_chain_info_cached_5s_then_fresh() -> None:
    clock = FakeClock()
    store = Store(Cache(1024, clock=clock))
    client = FakeClient({M_CHAIN_INFO: chain_info(10)})
    assert asyncio.run(store.chain_info(client)) == chain_info(10)
    client.results[M_CHAIN_INFO] = chain_info(11)
    assert asyncio.run(store.chain_info(client)) == chain_info(10)  # within 5 s
    assert len(client.calls) == 1
    clock.now += 5.1
    assert asyncio.run(store.chain_info(client)) == chain_info(11)  # TTL passed
    assert len(client.calls) == 2


def test_mempool_and_live_methods_never_cached() -> None:
    store = Store(Cache(1024))
    client = FakeClient({"pactus.blockchain.get_tx_pool_content": {"txs": []}})
    asyncio.run(store.query(client, "pactus.blockchain.get_tx_pool_content", {}))
    asyncio.run(store.query(client, "pactus.blockchain.get_tx_pool_content", {}))
    asyncio.run(store.query(client, "pactus.network.ping", {}))
    asyncio.run(store.query(client, "pactus.network.ping", {}))
    assert len(client.calls) == 4  # every call hit the node


def test_block_height_cached_forever() -> None:
    store = Store(Cache(1024))
    client = FakeClient({M_BLOCK_HEIGHT: {"height": 7}})
    r1 = asyncio.run(store.query(client, M_BLOCK_HEIGHT, {"hash": "abc"}))
    r2 = asyncio.run(store.query(client, M_BLOCK_HEIGHT, {"hash": "abc"}))
    assert r1 == r2 == {"height": 7}
    assert len(client.calls) == 1


def test_block_in_window_cached_by_height_then_hash() -> None:
    store = Store(Cache(1024))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: {"height": 99, "hash": "h99", "txs": []},
        }
    )
    b1 = asyncio.run(store.query(client, M_BLOCK, {"height": 99}))
    client.results[M_BLOCK] = {"height": 99, "hash": "h99-CHANGED", "txs": []}
    b2 = asyncio.run(store.query(client, M_BLOCK, {"height": 99}))
    assert b1 == b2  # served from cache, hash-identity protected
    assert len(client.calls) == 2  # first: block + chain info; second: no node call


def test_block_at_latest_height_never_cached() -> None:
    store = Store(Cache(1024))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: {"height": 100, "hash": "h100", "txs": []},
        }
    )
    asyncio.run(store.query(client, M_BLOCK, {"height": 100}))
    asyncio.run(store.query(client, M_BLOCK, {"height": 100}))
    block_calls = [c for c in client.calls if c[0] == M_BLOCK]
    assert len(block_calls) == 2  # never cached: height == last


def test_block_verbosity_2_never_cached() -> None:
    store = Store(Cache(1024))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: {"height": 99, "hash": "h99", "txs": []},
        }
    )
    asyncio.run(store.query(client, M_BLOCK, {"height": 99, "verbosity": 2}))
    asyncio.run(store.query(client, M_BLOCK, {"height": 99, "verbosity": 2}))
    block_calls = [c for c in client.calls if c[0] == M_BLOCK]
    assert len(block_calls) == 2


def test_block_verbosity_keys_are_separate() -> None:
    store = Store(Cache(1024))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: {"height": 99, "hash": "h99", "shape": "v0"},
        }
    )
    v0 = asyncio.run(store.query(client, M_BLOCK, {"height": 99, "verbosity": 0}))
    assert v0["shape"] == "v0"
    # A v1 ask for the same block must not be answered with the cached v0
    # payload: v0 and v1 are different wire shapes.
    client.results[M_BLOCK] = {"height": 99, "hash": "h99", "shape": "v1"}
    v1 = asyncio.run(store.query(client, M_BLOCK, {"height": 99, "verbosity": 1}))
    assert v1["shape"] == "v1"
    # Each verbosity is now served from its own cache entry.
    client.results[M_BLOCK] = {"height": 99, "hash": "h99-CHANGED", "shape": "stale"}
    assert (
        asyncio.run(store.query(client, M_BLOCK, {"height": 99, "verbosity": 0}))["shape"] == "v0"
    )
    assert (
        asyncio.run(store.query(client, M_BLOCK, {"height": 99, "verbosity": 1}))["shape"] == "v1"
    )
    block_calls = [c for c in client.calls if c[0] == M_BLOCK]
    assert len(block_calls) == 2  # one fetch per verbosity; the rest cached


@pytest.mark.parametrize(
    "corrupt_block",
    [
        {"height": 99, "txs": []},  # hash missing entirely
        {"height": 99, "hash": 42, "txs": []},  # hash not a string
        {"height": True, "hash": "h99", "txs": []},  # height is a bool
    ],
)
def test_corrupt_block_in_window_never_enters_cache(corrupt_block: dict[str, Any]) -> None:
    store = Store(Cache(1024))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: corrupt_block,
        }
    )
    asyncio.run(store.query(client, M_BLOCK, {"height": 99}))
    asyncio.run(store.query(client, M_BLOCK, {"height": 99}))
    block_calls = [c for c in client.calls if c[0] == M_BLOCK]
    assert len(block_calls) == 2  # never cached: a corrupt entry must not pollute the index


def test_new_pruning_height_invalidates_stale_blocks() -> None:
    clock = FakeClock()
    store = Store(Cache(1024, clock=clock))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: {"height": 50, "hash": "h50", "txs": []},
        }
    )
    asyncio.run(store.query(client, M_BLOCK, {"height": 50}))
    assert len([c for c in client.calls if c[0] == M_BLOCK]) == 1
    # Node advances and prunes past height 50; the 5 s TTL lets it through.
    clock.now += 5.1
    client.results[M_CHAIN_INFO] = chain_info(200, pruning=60)
    asyncio.run(store.chain_info(client))
    asyncio.run(store.query(client, M_BLOCK, {"height": 50}))
    block_calls = [c for c in client.calls if c[0] == M_BLOCK]
    assert len(block_calls) == 2  # stale block re-fetched, not served from cache


def test_pruning_height_itself_is_evicted() -> None:
    # Live pruned nodes drop the block AT pruning_height (first kept = +1).
    clock = FakeClock()
    store = Store(Cache(1024, clock=clock))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: {"height": 60, "hash": "h60", "txs": []},
        }
    )
    asyncio.run(store.query(client, M_BLOCK, {"height": 60}))
    clock.now += 5.1
    client.results[M_CHAIN_INFO] = chain_info(200, pruning=60)
    asyncio.run(store.chain_info(client))
    asyncio.run(store.query(client, M_BLOCK, {"height": 60}))
    assert len([c for c in client.calls if c[0] == M_BLOCK]) == 2


def test_block_fetch_pulls_chain_info_once_when_cache_empty() -> None:
    store = Store(Cache(1024))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: {"height": 99, "hash": "h99", "txs": []},
        }
    )
    asyncio.run(store.query(client, M_BLOCK, {"height": 99}))
    # One block call + exactly one chain-info call (the 5-s toll).
    assert [c[0] for c in client.calls].count(M_BLOCK) == 1
    assert [c[0] for c in client.calls].count(M_CHAIN_INFO) == 1


def test_parallel_block_misses_single_flight() -> None:
    store = Store(Cache(1024))
    client = FakeClient(
        {
            M_CHAIN_INFO: chain_info(100),
            M_BLOCK: {"height": 99, "hash": "h99", "txs": []},
        },
        delay=0.02,
    )

    async def main() -> None:
        await asyncio.gather(
            store.query(client, M_BLOCK, {"height": 99}),
            store.query(client, M_BLOCK, {"height": 99}),
            store.query(client, M_BLOCK, {"height": 99}),
        )

    asyncio.run(main())
    assert len([c for c in client.calls if c[0] == M_BLOCK]) == 1
