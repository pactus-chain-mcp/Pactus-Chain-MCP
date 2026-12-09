"""Address transaction history from the PactusScan explorer API.

No Pactus node RPC lists the transactions of an arbitrary address, so this
one tool reads a third-party explorer. It is on by default (mainnet and
testnet), PACTUS_ENABLE_ADDRESS_HISTORY=0 turns it off, and every answer
names its source.

The explorer is treated like an untrusted node: the host is fixed in code
per network (no URL setting), the body is read in a capped stream, every
number must be a real integer, identifiers pass the same check as node
identifiers, memos are wrapped as untrusted text, and the explorer's own
error text never reaches the model.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from typing import Any, Protocol

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

from pactus_chain_mcp import __version__
from pactus_chain_mcp.config import Config
from pactus_chain_mcp.payload import PAYLOAD_TYPES
from pactus_chain_mcp.rpc import CONNECT_TIMEOUT_S, RETRY_BACKOFF_S
from pactus_chain_mcp.schemas import HISTORY, shape
from pactus_chain_mcp.shaping import amount_pair, check_identifier, iso_utc, wrap_untrusted

log = logging.getLogger("pactus_chain_mcp.history")

# The only hosts this module can reach. Localnet has no explorer.
API_BASE = {
    "mainnet": "https://api.pactusscan.com",
    "testnet": "https://api-testnet.pactusscan.com",
}
EXPLORER_BASE = {
    "mainnet": "https://pactusscan.com",
    "testnet": "https://phoenix.pactusscan.com",
}
SOURCE_LABEL = "pactusscan.com (third-party explorer, not your node)"

# Bounds the third-party download; the 64 KiB output cap protects the model.
MAX_BODY_BYTES = 1024 * 1024
# One memo must not decide where the 64 KiB output cap cuts the answer.
MEMO_CAP = 1024

TREASURY_WIRE = "0" * 42
_DIRECTIONS = {1: "in", 2: "out"}
_HASH_RE = re.compile(r"[0-9a-f]{64}")


class HistoryError(ToolError):
    """A failure the model can read. The explorer's own text is never in it."""


UNAVAILABLE = (
    "PactusScan (the third-party explorer behind this tool) did not answer."
    " Try again later, or look the address up on pactusscan.com."
)
RATE_LIMITED = "PactusScan is rate-limiting this server. Wait a minute, then try again."
UNREADABLE = "PactusScan sent an answer this server cannot read safely."


class HistoryClientLike(Protocol):
    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def fetch(self, address: str, page: int, limit: int) -> dict[str, Any]: ...


def history_available(config: Config) -> bool:
    """The tool is registered only when not switched off AND the network has an
    explorer (localnet has none)."""
    return config.address_history_enabled and config.network in API_BASE


class HistoryClient:
    def __init__(self, config: Config, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        if config.network not in API_BASE:
            raise ValueError(f"no explorer for network {config.network!r}")
        self._base = API_BASE[config.network]
        self._timeout_s = config.timeout_s
        self._transport = transport
        self._client: httpx2.AsyncClient | None = None

    async def start(self) -> None:
        self._client = httpx2.AsyncClient(
            base_url=self._base,
            timeout=httpx2.Timeout(
                connect=CONNECT_TIMEOUT_S, read=self._timeout_s, write=5.0, pool=5.0
            ),
            transport=self._transport,
            # A generic client name: no user identity leaves the machine.
            headers={"User-Agent": f"pactus-chain-mcp/{__version__}"},
            trust_env=False,
            follow_redirects=False,
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def fetch(self, address: str, page: int, limit: int) -> dict[str, Any]:
        """GET one page. `address` must already be validated (bech32m,
        lowercase alphanumeric), so it is safe in the URL path."""
        client = self._client
        if client is None:
            raise HistoryError(UNAVAILABLE)
        path = f"/api/v1/account/{address}/txs"
        params = {"page": str(page), "limit": str(limit)}
        attempts = 1 + len(RETRY_BACKOFF_S)
        for attempt in range(attempts):
            if attempt > 0:
                await asyncio.sleep(RETRY_BACKOFF_S[attempt - 1])
            try:
                status, raw = await self._get_capped(client, path, params)
            except httpx2.TransportError as exc:
                if attempt + 1 < attempts:
                    log.warning(
                        "pactusscan transport error %s, retry %d", type(exc).__name__, attempt + 1
                    )
                    continue
                log.error("pactusscan transport error after %d attempts: %s", attempts, exc)
                raise HistoryError(UNAVAILABLE) from None
            if status == 429:
                log.error("pactusscan HTTP 429")
                raise HistoryError(RATE_LIMITED)
            if status >= 500 and attempt + 1 < attempts:
                log.warning("pactusscan HTTP %d, retry %d", status, attempt + 1)
                continue
            if status != 200:
                log.error("pactusscan HTTP %d", status)
                raise HistoryError(UNAVAILABLE)
            try:
                body: Any = json.loads(raw)
            except ValueError:
                log.error("pactusscan answer is not JSON")
                raise HistoryError(UNREADABLE) from None
            if not isinstance(body, dict):
                log.error("pactusscan answer is not an object")
                raise HistoryError(UNREADABLE)
            return body
        raise HistoryError(UNAVAILABLE)

    async def _get_capped(
        self, client: httpx2.AsyncClient, path: str, params: dict[str, str]
    ) -> tuple[int, bytes]:
        request = client.build_request("GET", path, params=params)
        response = await client.send(request, stream=True)
        chunks: list[bytes] = []
        total = 0
        try:
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > MAX_BODY_BYTES:
                    log.error("pactusscan answer exceeded %d bytes", MAX_BODY_BYTES)
                    raise HistoryError(UNREADABLE)
                chunks.append(chunk)
        finally:
            with contextlib.suppress(httpx2.TransportError):
                await response.aclose()
        return response.status_code, b"".join(chunks)


def _int(value: Any, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        log.error("pactusscan field %s is not an integer >= %d", field, minimum)
        raise HistoryError(UNREADABLE)
    return value


def _shape_tx(tx: Any) -> dict[str, Any]:
    if not isinstance(tx, dict):
        log.error("pactusscan tx entry is not an object")
        raise HistoryError(UNREADABLE)
    tx_hash = tx.get("hash")
    if not isinstance(tx_hash, str) or not _HASH_RE.fullmatch(tx_hash):
        log.error("pactusscan tx hash is not 64 lowercase hex")
        raise HistoryError(UNREADABLE)
    out: dict[str, Any] = {"id": tx_hash}
    out["block_height"] = _int(tx.get("block_height"), "block_height", minimum=1)
    block_time = _int(tx.get("block_time"), "block_time")
    out["block_time"] = block_time
    iso = iso_utc(block_time)
    if iso is not None:
        out["block_time_iso"] = iso
    payload_type = _int(tx.get("payload_type"), "payload_type")
    out["payload_type"] = payload_type
    out["payload_name"] = PAYLOAD_TYPES.get(payload_type, "unknown")
    direction = _int(tx.get("direction"), "direction")
    out["direction"] = _DIRECTIONS.get(direction, "unknown")
    for name in ("amount", "fee"):
        out[f"{name}_nanopac"], out[f"{name}_pac"] = amount_pair(_int(tx.get(name), name))
    sender = tx.get("sender")
    if sender == TREASURY_WIRE:
        out["sender"] = "treasury"
    elif sender:
        out["sender"] = check_identifier(sender)
    receiver = tx.get("receiver")
    if receiver:
        out["receiver"] = check_identifier(receiver)
    if "recipient_count" in tx:
        out["recipient_count"] = _int(tx["recipient_count"], "recipient_count")
    memo = tx.get("memo")
    if isinstance(memo, str) and memo:
        if len(memo) > MEMO_CAP:
            out["memo"] = {"untrusted_text": memo[:MEMO_CAP], "truncated": True}
        else:
            out["memo"] = wrap_untrusted(memo)
    return out


def shape_history(
    raw: dict[str, Any], *, network: str, address: str, page: int, limit: int
) -> dict[str, Any]:
    """The tool answer: the source label first, then the page facts and the
    txs (newest first, as PactusScan sends them). Anything malformed refuses
    the whole answer; no partial third-party data ships."""
    txs = raw.get("txs")
    if not isinstance(txs, list):
        log.error("pactusscan answer has no txs list")
        raise HistoryError(UNREADABLE)
    out: dict[str, Any] = {
        "source": SOURCE_LABEL,
        "source_url": f"{EXPLORER_BASE[network]}/address/{address}",
        "address": address,
        "page": page,
        "pages": _int(raw.get("pages"), "pages"),
        "total": _int(raw.get("total"), "total"),
        # Cap before shaping: never expand more than was asked for.
        "txs": [_shape_tx(tx) for tx in txs[:limit]],
    }
    return shape(out, HISTORY, network=network)
