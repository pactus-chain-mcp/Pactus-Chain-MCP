"""Tiny cache for immutable data: TTL + LRU byte budget + single-flight.

The cache policy is the single source of truth here:
  - get_blockchain_info: TTL 5 s (throttle, not a truth source).
  - get_block_height (hash -> height): immutable, forever.
  - get_block: only while pruning_height < height < last_height (finality margin
    0, settled live: a committed block is final); key (height, hash,
    verbosity) — v0/v1 are different wire shapes; verbosity 2 never cached
    (too big); pruned heights evicted on new chain info.
  - Never cached: transactions, accounts, validators, mempool, consensus, peers,
    ping, node/network info, fee estimates.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import OrderedDict
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from pactus_chain_mcp.rpc import RpcClientLike

T = TypeVar("T")
Key = str | tuple[object, ...]

FOREVER = math.inf
TTL_CHAIN_INFO_S = 5.0
FINALITY_MARGIN = 0  # settled live: committed Pactus blocks are BFT-final

M_CHAIN_INFO = "pactus.blockchain.get_blockchain_info"
M_BLOCK = "pactus.blockchain.get_block"
M_BLOCK_HEIGHT = "pactus.blockchain.get_block_height"


def in_finality_window(height: int, chain_info: dict[str, Any]) -> bool:
    """True while the block at `height` is committed and not yet prunable."""
    last = chain_info.get("last_block_height")
    if not isinstance(last, int):
        return False
    pruning = chain_info.get("pruning_height", 0)
    if type(pruning) is not int:
        pruning = 0
    # Live pruned nodes drop the block AT pruning_height: first kept = +1.
    return pruning < height < last - FINALITY_MARGIN


class SingleFlight:
    """N parallel waits on one key collapse into one loader run."""

    def __init__(self) -> None:
        self._inflight: dict[Key, asyncio.Task[Any]] = {}

    async def do(self, key: Key, loader: Callable[[], Coroutine[Any, Any, T]]) -> T:
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(loader())
            self._inflight[key] = task
        try:
            value: T = await task
            return value
        finally:
            if self._inflight.get(key) is task:
                del self._inflight[key]


@dataclass
class _Entry:
    value: dict[str, Any]
    size: int
    expires_at: float | None  # None = forever
    height: int | None = None


class Cache:
    """TTL + LRU-by-size dict of result objects. Not thread-safe; one event loop."""

    def __init__(self, max_bytes: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._max_bytes = max_bytes
        self._clock = clock
        self._entries: OrderedDict[Key, _Entry] = OrderedDict()  # order = LRU
        self._used = 0

    @property
    def used_bytes(self) -> int:
        return self._used

    def get(self, key: Key) -> dict[str, Any] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.expires_at is not None and entry.expires_at <= self._clock():
            self._remove(key)
            return None
        self._entries.move_to_end(key)
        return entry.value

    def set(
        self,
        key: Key,
        value: dict[str, Any],
        ttl: float,
        *,
        height: int | None = None,
    ) -> None:
        expires_at = None if ttl == FOREVER else self._clock() + ttl
        size = len(json.dumps(value, separators=(",", ":"), sort_keys=True).encode())
        old = self._entries.pop(key, None)
        if old is not None:
            self._used -= old.size
        self._entries[key] = _Entry(value, size, expires_at, height)
        self._used += size
        self._evict()

    def evict_blocks_below(self, pruning_height: int) -> None:
        stale = [
            key
            for key, entry in self._entries.items()
            if entry.height is not None and entry.height < pruning_height
        ]
        for key in stale:
            self._remove(key)

    def _remove(self, key: Key) -> None:
        entry = self._entries.pop(key)
        self._used -= entry.size

    def _evict(self) -> None:
        # LRU: the oldest entry is the first one in the dict.
        while self._used > self._max_bytes and self._entries:
            self._remove(next(iter(self._entries)))


class Store:
    """Applies the cache policy around one RpcClient. Tools call Store only."""

    def __init__(self, cache: Cache) -> None:
        self._cache = cache
        self._flight = SingleFlight()
        self._block_index: dict[int, str] = {}

    async def chain_info(self, client: RpcClientLike) -> dict[str, Any]:
        return await self.query(client, M_CHAIN_INFO, {})

    async def query(
        self, client: RpcClientLike, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        cached = self._lookup(method, params)
        if cached is not None:
            return cached
        if method not in (M_CHAIN_INFO, M_BLOCK, M_BLOCK_HEIGHT):
            return await client.post(method, params)
        return await self._flight.do(
            self._flight_key(method, params), lambda: self._load(client, method, params)
        )

    def _lookup(self, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if method == M_CHAIN_INFO:
            return self._cache.get("chain_info")
        if method == M_BLOCK_HEIGHT:
            return self._cache.get(("block_height", params.get("hash")))
        if method == M_BLOCK:
            height = params.get("height")
            info = self._cache.get("chain_info")
            if isinstance(height, int) and info is not None and in_finality_window(height, info):
                hash_ = self._block_index.get(height)
                if hash_ is not None:
                    # Per-verbosity: v0/v1 are different wire shapes of the same
                    # block; serving one where the other was asked is wrong.
                    return self._cache.get(("block", height, hash_, params.get("verbosity", 1)))
        return None

    @staticmethod
    def _flight_key(method: str, params: dict[str, Any]) -> Key:
        if method == M_CHAIN_INFO:
            return "chain_info"
        if method == M_BLOCK_HEIGHT:
            return ("block_height", params.get("hash"))
        # Key on both selectors plus verbosity: a get_block may arrive by
        # height or hash, and v0/v1/v2 are different wire shapes, so each
        # needs its own key and its own flight.
        return ("block", params.get("height"), params.get("hash"), params.get("verbosity", 1))

    async def _load(
        self, client: RpcClientLike, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        result = await client.post(method, params)
        info = self._cache.get("chain_info")
        if method == M_BLOCK and info is None:
            # Window check needs fresh chain info; this is the 5-s-toll call.
            info = await self.query(client, M_CHAIN_INFO, {})
        self._store(method, params, result, info)
        return result

    def _store(
        self,
        method: str,
        params: dict[str, Any],
        result: dict[str, Any],
        info: dict[str, Any] | None,
    ) -> None:
        if method == M_CHAIN_INFO:
            self._cache.set("chain_info", result, TTL_CHAIN_INFO_S)
            pruning = result.get("pruning_height")
            if type(pruning) is int and pruning > 0:
                # The block at pruning_height is gone too: evict through it.
                self._cache.evict_blocks_below(pruning + 1)
                self._block_index = {h: x for h, x in self._block_index.items() if h > pruning}
        elif method == M_BLOCK_HEIGHT:
            self._cache.set(("block_height", params.get("hash")), result, FOREVER)
        elif method == M_BLOCK:
            verbosity = params.get("verbosity", 1)
            if verbosity == 2:
                return  # too big, never cached
            height = result.get("height")
            block_hash = result.get("hash")
            # A compromised node may omit the keys: never trust a corrupt
            # entry into the block index.
            if (
                info is None
                or isinstance(height, bool)
                or not isinstance(height, int)
                or not isinstance(block_hash, str)
                or not in_finality_window(height, info)
            ):
                return
            self._block_index[height] = block_hash
            self._cache.set(
                ("block", height, result["hash"], verbosity), result, FOREVER, height=height
            )
