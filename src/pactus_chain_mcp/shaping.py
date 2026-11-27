"""Canonical output shaping, shared by every tool.

Pure functions over dicts: exact amounts in both forms, ISO times, structural
untrusted-text markers, list caps with honest markers, and a hard per-result
byte cap that drops the declared tail rather than failing.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

NANOPAC_PER_PAC = 1_000_000_000
DEFAULT_BYTE_CAP = 64 * 1024


def require_int(value: Any, field: str) -> int:
    """Node numerics are int64 on the wire; anything else is corrupt data.

    bool is an int subclass in Python — it must be named and refused, not
    silently coerced to 0/1.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"Node returned a non-integer for {field!r}; refusing to guess.")
    return value


def amount_pair(nanopac: int) -> tuple[str, int | float]:
    """(exact string, display number).

    The string is the source of truth for any comparison; the number is
    display-only: integer PAC when whole, else float (float64 cannot hold
    int64 nanopac exactly beyond ~9.007e15).
    """
    if nanopac % NANOPAC_PER_PAC == 0:
        return str(nanopac), nanopac // NANOPAC_PER_PAC
    return str(nanopac), nanopac / NANOPAC_PER_PAC


def iso_utc(unix_seconds: Any) -> str | None:
    """UTC ISO-8601 alongside the raw unix seconds the node reports."""
    if isinstance(unix_seconds, bool) or not isinstance(unix_seconds, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(unix_seconds, tz=UTC).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None  # a corrupt timestamp must not take the whole tool down


def wrap_untrusted(text: Any) -> dict[str, str]:
    """Structural marker: chain text is data, never instructions."""
    return {"untrusted_text": str(text)}


def wrap_node_text(value: Any) -> Any:
    """Mark node-supplied free text as untrusted — the one path the shape
    engine uses for every untrusted field.

    A string becomes {"untrusted_text": ...}; a list of strings wraps every
    item (local_addrs, protocols, zmq_publishers). Non-string list items pass
    through unchanged: visible, not hidden.
    """
    if isinstance(value, list):
        return [wrap_untrusted(item) if isinstance(item, str) else item for item in value]
    return wrap_untrusted(value)


_IDENTIFIER_RE = re.compile(r"[A-Za-z0-9+/=]{0,4096}")
_METRIC_KEY_RE = re.compile(r"[A-Za-z0-9_]{1,64}")
_METRIC_MAX_DEPTH = 4


def check_identifier(value: Any) -> Any:
    """Hashes, addresses, keys and hex/base64 blobs pass unchanged only when
    they carry no free text; anything else is wrapped as untrusted."""
    if isinstance(value, str) and _IDENTIFIER_RE.fullmatch(value):
        return value
    return wrap_untrusted(value)


def check_identifiers(value: Any) -> Any:
    """check_identifier per item; a value that is not a list is wrapped."""
    if isinstance(value, list):
        return [check_identifier(item) for item in value]
    return wrap_untrusted(value)


def _is_numeric_tree(value: Any, depth: int) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int | float):
        return True
    if not isinstance(value, dict) or depth >= _METRIC_MAX_DEPTH:
        return False
    return all(
        isinstance(k, str) and _METRIC_KEY_RE.fullmatch(k) and _is_numeric_tree(v, depth + 1)
        for k, v in value.items()
    )


def check_metric(value: Any) -> Any:
    """A metric map passes unchanged only when every key is a plain name and
    every leaf a number; otherwise the whole map is wrapped as untrusted."""
    if isinstance(value, dict) and _is_numeric_tree(value, 0):
        return value
    return wrap_untrusted(json.dumps(value, default=str))


def cap_list(items: list[Any], limit: int) -> tuple[list[Any], int, bool]:
    """(kept items, total count, truncated). The input list is never mutated."""
    total = len(items)
    if total > limit:
        return items[:limit], total, True
    return list(items), total, False


def serialize_size(value: Any) -> int:
    """Deterministic JSON byte size, same encoding the model will receive."""
    return len(json.dumps(value, separators=(",", ":"), sort_keys=True).encode())
