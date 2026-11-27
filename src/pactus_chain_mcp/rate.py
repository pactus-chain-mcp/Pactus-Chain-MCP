"""The read-tool rate limit: one token per call, the broadcaster exempt."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

from mcp.server.mcpserver.exceptions import ToolError

# Burst capacity: rapid calls pass up to this, then the per-minute rate
# refills the bucket.
READ_BURST = 10


class TokenBucket:
    """Refill in tokens per minute, capped at the burst capacity.

    take() is synchronous — no await between the check and the spend — so
    concurrent tool calls in one server cannot overspend the bucket.
    """

    def __init__(
        self, per_min: int, burst: int = READ_BURST, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._per_min = per_min
        self._capacity = float(burst)
        self._tokens = float(burst)
        self._clock = clock
        self._updated = clock()

    def take(self) -> None:
        """Consume one token; refuse with the wait to the next token if none."""
        if self._per_min <= 0:
            return  # off (the config refuses anything below 0)
        self._refill()
        if self._tokens < 1.0:
            wait_s = (1.0 - self._tokens) * 60.0 / self._per_min
            raise ToolError(f"Slow down: retry in {math.ceil(wait_s)} seconds.")
        self._tokens -= 1.0

    def _refill(self) -> None:
        now = self._clock()
        self._tokens = min(
            self._capacity, self._tokens + (now - self._updated) * self._per_min / 60.0
        )
        self._updated = now
