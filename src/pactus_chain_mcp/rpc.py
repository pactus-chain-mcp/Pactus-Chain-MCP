"""One async JSON-RPC client for the server lifetime, with the model-readable error model.

Every failure the model can act on is a subclass of `RpcError` (a `ToolError`):
the message is bounded, safe to show, and says the fix. Full detail stays in
the stderr log.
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

from pactus_chain_mcp.config import Config

log = logging.getLogger("pactus_chain_mcp.rpc")

CONNECT_TIMEOUT_S = 2.0
RETRY_BACKOFF_S = (0.5, 1.0)
# A node answer is read in a stream and aborted past this size: a compromised
# node must not be able to fill the machine's memory.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_UNAUTH_CODE = -32098
# The node's error text only picks a fixed category — it never reaches the
# model. Every Pactus error arrives as code -32098 with the gRPC status
# embedded in the text (recorded node answers).
_GRPC_CODE_RE = re.compile(r"code = (\w+)")


class RpcClientLike(Protocol):
    """The node-call surface the cache layer depends on (RpcClient or a fake)."""

    async def post(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        retry: bool = True,
    ) -> dict[str, Any]: ...


class RpcError(ToolError):
    """An anticipated RPC failure; str() is safe to show to the model."""


class RpcUnavailableError(RpcError):
    def __init__(self, url: str, detail: str) -> None:
        super().__init__(f"Pactus node unreachable at {url} ({detail}). Is it running?")


class RpcAuthError(RpcError):
    CREDENTIALS = "Node requires credentials. Check PACTUS_AUTH_USER/PACTUS_AUTH_PASS."
    REJECTED = "Node rejected credentials. Check PACTUS_AUTH_USER/PACTUS_AUTH_PASS."


class RpcNodeError(RpcError):
    """A JSON-RPC error from the node. The node's message only chooses a
    fixed category — it is NEVER shown to the model (a compromised node could
    otherwise inject instructions through the error channel). The full
    original goes to the server log only, never the model."""

    def __init__(self, code: object, message: str) -> None:
        # Both halves stay out of the model message: code is any JSON value a
        # compromised node may send, message is attacker-writable text.
        code_text = str(code)[:32] if isinstance(code, int) else "?"
        log.error("node error code=%s: %s", code_text, message)
        # The fixed category, so callers can branch without matching text.
        self.category = _node_error_category(message)
        super().__init__(_NODE_ERROR_MESSAGES[self.category])


def _node_error_category(message: str) -> str:
    lowered = message.lower()
    # The desc phrases win over the gRPC name: Pactus wraps "transaction not
    # found" in InvalidArgument and signature failures in Canceled.
    if "already submitted" in lowered or "submitted before" in lowered:
        return "already submitted"
    if "not found" in lowered:
        return "not found"
    if any(
        phrase in lowered
        for phrase in (
            "memo length exceeded",
            "no public key",
            "too many recipients",
            "couldn't decode transaction",
            "invalid public key",
            "invalid transaction id",
            "invalid signature",
        )
    ):
        return "invalid input"
    grpc = _GRPC_CODE_RE.search(message)
    if grpc:
        name = grpc.group(1)
        if name == "NotFound":
            return "not found"
        if name == "InvalidArgument":
            return "invalid input"
        if name == "AlreadyExists":
            return "already submitted"
        # Unauthenticated is mapped before this class is reached (rpc.py's
        # error branch); any other gRPC name falls through to unknown.
    return "unknown node error"


_NODE_ERROR_MESSAGES = {
    "not found": (
        "Node error: not found — no such account, validator, public key, transaction, or block."
    ),
    "invalid input": (
        "Node error: invalid input — the node refused the transaction or"
        " parameter (decoding, memo length, recipient count, key, signature)."
    ),
    "already submitted": (
        "Node error: already submitted — the node has already seen this transaction id."
    ),
    "unknown node error": (
        "Node error: unknown — the node refused the call; the full error is in the server log."
    ),
}


class RpcUnexpectedError(RpcError):
    def __init__(self, detail: str) -> None:
        log.error("unexpected RPC failure: %s", detail)
        super().__init__("Error talking to the Pactus node. Details are in the server log.")


class RpcResponseTooLargeError(RpcError):
    def __init__(self) -> None:
        detail = f"node response exceeded {MAX_RESPONSE_BYTES // (1024 * 1024)} MiB"
        log.error("%s", detail)
        super().__init__(
            "The node's answer is too large to be safe. The node may be"
            " compromised or misconfigured."
        )


class RpcClient:
    def __init__(self, config: Config, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._config = config
        self._transport = transport
        self._client: httpx2.AsyncClient | None = None
        self._id = 0

    async def start(self) -> None:
        # "Node down" must fail in seconds, not timeout_s x parallel calls.
        timeout = httpx2.Timeout(
            connect=CONNECT_TIMEOUT_S, read=self._config.timeout_s, write=5.0, pool=5.0
        )
        auth = (
            httpx2.BasicAuth(self._config.auth_user, self._config.auth_pass)
            if self._config.auth_user is not None and self._config.auth_pass is not None
            else None
        )
        self._client = httpx2.AsyncClient(
            base_url=self._config.jsonrpc_url,
            timeout=timeout,
            auth=auth,
            transport=self._transport,
            # Node traffic goes to one configured URL: your env
            # proxies must never see it (credentials ride on the header).
            trust_env=False,
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _next_id(self) -> int:
        # Monotonic per client, never fixed: a node may dedupe by id.
        self._id += 1
        return self._id

    async def post(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        retry: bool = True,
    ) -> dict[str, Any]:
        """Call one node method and return its `result` object ({} for null).

        Raises an RpcError subclass on every failure path.
        """
        body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
            "params": params or {},
        }
        client = self._client
        if client is None:
            raise RpcUnexpectedError("client not started")

        attempts = 1 + len(RETRY_BACKOFF_S) if retry else 1
        url = self._config.jsonrpc_url
        for attempt in range(attempts):
            if attempt > 0:
                await asyncio.sleep(RETRY_BACKOFF_S[attempt - 1])
            try:
                status, raw = await self._post_capped(client, body)
            except httpx2.TransportError as exc:
                # Full family: connect/read/write timeouts, RemoteProtocolError
                # (node restart mid-session), plain read errors.
                detail = type(exc).__name__
                if attempt + 1 < attempts:
                    log.warning("transport error %s on %s, retry %d", detail, method, attempt + 1)
                    continue
                log.error(
                    "transport error %s on %s after %d attempts: %s", detail, method, attempts, exc
                )
                raise RpcUnavailableError(url, detail) from exc

            if status in (401, 403):
                # Only a proxy/gateway reports it this way; the node itself
                # answers HTTP 200 + JSON-RPC Unauthenticated.
                raise RpcAuthError(RpcAuthError.REJECTED)
            if status >= 500:
                if attempt + 1 < attempts:
                    log.warning("HTTP %d on %s, retry %d", status, method, attempt + 1)
                    continue
                raise RpcUnavailableError(url, f"HTTP {status}")
            return self._parse(method, status, raw)
        raise RpcUnexpectedError("retry loop exited without a result")

    async def _post_capped(
        self, client: httpx2.AsyncClient, body: dict[str, Any]
    ) -> tuple[int, bytes]:
        """Send and read the answer in a stream, aborting past MAX_RESPONSE_BYTES."""
        request = client.build_request("POST", "/", json=body)
        response = await client.send(request, stream=True)
        chunks: list[bytes] = []
        total = 0
        try:
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    raise RpcResponseTooLargeError()
                chunks.append(chunk)
        finally:
            # Never let a failed close mask the original outcome.
            with contextlib.suppress(httpx2.TransportError):
                await response.aclose()
        return response.status_code, b"".join(chunks)

    def _parse(self, method: str, status: int, raw: bytes) -> dict[str, Any]:
        try:
            body: Any = json.loads(raw)
        except ValueError:
            raise RpcUnexpectedError(f"HTTP {status}: body is not JSON") from None
        if (
            not isinstance(body, dict)
            or body.get("jsonrpc") != "2.0"
            or ("result" not in body and "error" not in body)
        ):
            raise RpcUnexpectedError(f"HTTP {status}: body is not JSON-RPC-shaped")

        if "error" in body:
            err = body["error"]
            code: object = err.get("code") if isinstance(err, dict) else "?"
            message = str(err.get("message", "")) if isinstance(err, dict) else str(err)
            # The node's own Unauthenticated (HTTP 200), checked before the
            # generic node-error branch (missing/wrong creds).
            if code == _UNAUTH_CODE and "Unauthenticated" in message:
                raise RpcAuthError(RpcAuthError.CREDENTIALS)
            # Node error strings can echo user input: untrusted, bound them.
            raise RpcNodeError(code, message)

        result = body["result"]
        if result is None:
            return {}
        if not isinstance(result, dict):
            raise RpcUnexpectedError(f"{method}: result is not an object")
        return result
