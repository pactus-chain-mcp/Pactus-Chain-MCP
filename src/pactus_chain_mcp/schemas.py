"""One canonical output model per tool — the contract layer.

A tool declares its fields (kind, default, list cap, byte-cap trim order) and
`shape(raw, schema, caps)` produces the canonical result. The output contract
lives here, in exactly one place, and is tested here. Tools stay thin.

Field kinds:
  plain      pass through as-is
  amount     node value in nanopac (balance, tx value, fee, total_power,
              committee_power — the power fields are nanopac on the wire:
              state.go sums int64(Stake); localnet's 4 is the bootstrap
              artifact, Stake=0 validators each count as power 1) ->
              <name>_nanopac (exact string) + <name>_pac (number);
              no bare amount key survives
  time       raw unix seconds kept + <name>_iso alongside
  untrusted  wrapped as {"untrusted_text": ...}
  identifier hash/address/key/hex: unchanged if plain alphanumeric
              (+ base64 "+/="), otherwise wrapped as untrusted
  identifiers  a list, each item checked as an identifier
  metric     numeric map: unchanged if plain-name keys and number
              leaves, otherwise the whole map is wrapped as untrusted

List fields with `list_cap` get <name>_total + truncated markers; the
`caps` argument carries the tool's validated limit (default from list_cap).
If the shaped result still exceeds `byte_cap`, the `drop_first` list is
trimmed (binary search) and `truncated` + `note` are set. The optional
`network` argument sets the server-generated configured-network field on
the top-level answer (callers pass it per tool, never for list items).

Boundary: `get_block`'s tx items (payload oneof, per-tx amounts) are shaped
by the payload parser; this schema caps and drops the tx list only.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from pactus_chain_mcp.shaping import (
    DEFAULT_BYTE_CAP,
    amount_pair,
    cap_list,
    check_identifier,
    check_identifiers,
    check_metric,
    iso_utc,
    require_int,
    serialize_size,
    wrap_node_text,
)

ABSENT = object()

DEFAULT_TX_LIMIT = 50
MAX_TX_LIMIT = 500
DEFAULT_POOL_LIMIT = 100
MAX_POOL_LIMIT = 1000


_TEXT_GUARDS: dict[str, Callable[[Any], Any]] = {
    "untrusted": wrap_node_text,
    "identifier": check_identifier,
    "identifiers": check_identifiers,
    "metric": check_metric,
}


@dataclass(frozen=True)
class Field:
    name: str
    kind: str = "plain"
    default: Any = ABSENT
    list_cap: int | None = None
    drop_first: bool = False
    item_schema: Schema | None = None  # shape each dict item (lists of records)


@dataclass(frozen=True)
class Schema:
    tool: str
    fields: tuple[Field, ...]
    byte_cap: int = DEFAULT_BYTE_CAP


def shape(
    raw: dict[str, Any],
    schema: Schema,
    caps: dict[str, int] | None = None,
    network: str | None = None,
) -> dict[str, Any]:
    caps = caps or {}
    out: dict[str, Any] = {}
    for field in schema.fields:
        if field.name in raw:
            value = raw[field.name]
            if value is None:
                continue
        elif field.default is not ABSENT:
            value = field.default
        else:
            continue
        if field.kind == "amount":
            out[f"{field.name}_nanopac"], out[f"{field.name}_pac"] = amount_pair(
                require_int(value, field.name)
            )
            continue
        if value is None:  # a declared default of None: the key is part of the contract
            out[field.name] = None
            continue
        if field.kind == "time":
            out[field.name] = value
            iso = iso_utc(value)
            if iso is not None:
                out[f"{field.name}_iso"] = iso
            continue
        guard = _TEXT_GUARDS.get(field.kind)
        if guard is not None:
            out[field.name] = guard(value)
            continue
        if isinstance(value, list):
            if field.list_cap is not None:
                # Cap BEFORE shaping: a compromised node must not make the
                # server expand a 16 MiB list only to keep the first 100.
                limit = min(caps.get(field.name, field.list_cap), field.list_cap)
                value, total, truncated = cap_list(value, limit)
                if field.item_schema is not None:
                    value = [
                        shape(item, field.item_schema) if isinstance(item, dict) else item
                        for item in value
                    ]
                out[field.name] = value
                out[f"{field.name}_total"] = total
                if truncated:
                    out["truncated"] = True
                continue
            if field.item_schema is not None:
                value = [
                    shape(item, field.item_schema) if isinstance(item, dict) else item
                    for item in value
                ]
        out[field.name] = value
    if network is not None:
        # Server-generated (the configured network): after the field loop,
        # so a node-sent "network" in an undeclared schema cannot leak, and
        # before the cap, so it counts toward it. Tool level only.
        out["network"] = network
    return _apply_byte_cap(out, schema)


def _apply_byte_cap(out: dict[str, Any], schema: Schema) -> dict[str, Any]:
    if schema.byte_cap <= 0 or serialize_size(out) <= schema.byte_cap:
        return out
    out["truncated"] = True
    out["note"] = "result truncated by size"
    for field in schema.fields:
        if not field.drop_first:
            continue
        items = out.get(field.name)
        if not isinstance(items, list) or not items:
            continue
        # Largest prefix that fits; a dropped tail can never grow the result.
        lo, hi = 0, len(items) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            out[field.name] = items[:mid]
            if serialize_size(out) <= schema.byte_cap:
                lo = mid
            else:
                hi = mid - 1
        out[field.name] = items[:lo]
        if serialize_size(out) <= schema.byte_cap:
            return out
    # No list tail (or it did not help): shrink node-supplied strings until the
    # result fits. Enforcement, not an iteration count, ends the shrinking.
    # Copy first: plain fields may alias the cache entry — never mutate it.
    out = copy.deepcopy(out)
    _shrink_strings(out, schema.byte_cap)
    if serialize_size(out) > schema.byte_cap:
        # The node sent more data than the cap can carry even with every
        # string halved: fail closed instead of shipping an over-cap result.
        raise ToolError("The node's answer is too large to shape safely.")
    return out


def _shrink_strings(out: dict[str, Any], cap: int) -> None:
    # One pass halves every long string, so passes = log2(longest / 32).
    for _ in range(32):
        if serialize_size(out) <= cap or not _halve_long_strings(out):
            return


def _halve_long_strings(value: Any) -> bool:
    """Halve every string of 64+ chars, in place. True if anything changed."""
    changed = False

    def walk(node: Any) -> None:
        nonlocal changed
        if isinstance(node, dict):
            for key, sub in node.items():
                if isinstance(sub, str) and len(sub) >= 64:
                    node[key] = sub[: len(sub) // 2]
                    changed = True
                else:
                    walk(sub)
        elif isinstance(node, list):
            for i, sub in enumerate(node):
                if isinstance(sub, str) and len(sub) >= 64:
                    node[i] = sub[: len(sub) // 2]
                    changed = True
                else:
                    walk(sub)

    walk(value)
    return changed


# --- Schemas (fields declared in canonical output order) ---------------------

# Node free-text fields must ship marked untrusted — the registry
# test in test_shaping walks every schema to enforce this. memo and manifest_uri
# are wrapped by their producers before shaping, so they are not schema fields.
NODE_TEXT_FIELDS: frozenset[str] = frozenset(
    {
        "moniker",
        "agent",
        "protocols",
        "local_addrs",
        "services_names",
        "reachability",
        "zmq_publishers",
        "peer_id",
        "network_name",
        "error_message",
    }
)

CHAIN_INFO = Schema(
    "get_chain_info",
    (
        Field("last_block_height"),
        Field("last_block_hash", kind="identifier"),
        Field("last_block_time", kind="time"),
        Field("total_accounts"),
        Field("total_validators"),
        Field("active_validators"),
        Field("committee_size"),
        Field("total_power", kind="amount", default=0),
        Field("committee_power", kind="amount", default=0),
        Field("in_committee", default=False),
        Field("chain_type"),
        Field("sync_progress", default=1.0),
        Field("is_pruned", default=False),
        Field("pruning_height", default=None),
    ),
)

NODE_INFO = Schema(
    "get_node_info",
    (
        Field("network_name", kind="untrusted"),
        Field("moniker", kind="untrusted"),
        Field("agent", kind="untrusted"),
        Field("peer_id", kind="untrusted"),
        Field("started_at", kind="time"),
        Field("current_time", kind="time"),
        Field("reachability", kind="untrusted"),
        Field("services"),
        Field("services_names", kind="untrusted"),
        Field("local_addrs", kind="untrusted"),
        Field("protocols", kind="untrusted"),
        Field("clock_offset"),
        Field("connection_info"),
        Field("zmq_publishers", kind="untrusted"),
        # Server-generated (injected before shaping, not node text): the
        # configured endpoint, the configured network, the provenance label.
        Field("node_url"),
        Field("network"),
        Field("provenance"),
    ),
)

BLOCK = Schema(
    "get_block",
    (
        Field("height"),
        Field("hash", kind="identifier"),
        Field("block_time", kind="time"),
        Field("header"),
        Field("prev_cert"),
        Field("data", kind="identifier"),
        Field("txs", list_cap=MAX_TX_LIMIT, drop_first=True),
    ),
)

# group Network — wire: plain encoding/json (snake_case + omitempty;
# integers/enums stay numbers, map keys are strings — recorded node answers).

NETWORK_INFO = Schema(
    "get_network_info",
    (
        Field("network_name", kind="untrusted"),
        Field("connected_peers_count", default=0),
        Field("metric_info", kind="metric", default={}),
    ),
)

PEER = Schema(
    "list_peers.peer",
    (
        Field("status", default=0),
        Field("moniker", kind="untrusted"),
        Field("agent", kind="untrusted"),
        Field("peer_id", kind="untrusted"),
        Field("consensus_keys", kind="identifiers"),
        Field("consensus_addresses", kind="identifiers"),
        Field("services", default=0),
        Field("last_block_hash", kind="identifier"),
        Field("height", default=0),
        Field("last_sent", kind="time"),
        Field("last_received", kind="time"),
        Field("address"),
        Field("direction", default=0),
        Field("protocols", kind="untrusted"),
        Field("total_sessions", default=0),
        Field("completed_sessions", default=0),
        Field("metric_info", kind="metric", default={}),
        Field("outbound_hello_sent", default=False),
    ),
)

PEERS = Schema(
    "list_peers",
    (Field("peers", default=[], list_cap=100, drop_first=True, item_schema=PEER),),
)

# group Blockchain — wire: plain encoding/json (recorded node answers);
# the tx items inside BLOCK are already canonical (payload.canon_tx) before shaping.

BLOCK_HASH = Schema("get_block_hash", (Field("hash", kind="identifier"),))

BLOCK_HEIGHT = Schema("get_block_height", (Field("height"),))

PUBLIC_KEY = Schema("get_public_key", (Field("public_key", kind="identifier"),))

ACCOUNT = Schema(
    "get_account",
    (
        Field("hash", kind="identifier"),
        Field("data", kind="identifier"),
        Field("number", default=0),  # 0 = account never seen (treasury shape)
        Field("balance", kind="amount", default=0),
        Field("address", kind="identifier"),
        Field("anchor"),
    ),
)

VALIDATOR = Schema(
    "get_validator",
    (
        Field("hash", kind="identifier"),
        Field("data", kind="identifier"),
        Field("public_key", kind="identifier"),
        Field("number", default=0),  # 0 is a real number: the bootstrap validator
        Field("stake", kind="amount", default=0),
        Field("last_bonding_height", default=0),
        Field("last_sortition_height", default=0),
        Field("unbonding_height", default=0),
        Field("address", kind="identifier"),
        Field("availability_score", default=0.0),
        Field("protocol_version", default=0),
        Field("is_delegated", default=False),
        Field("delegate_owner", kind="identifier"),
        Field("delegate_share", kind="amount", default=0),
        Field("delegate_expiry", default=0),
    ),
)

COMMITTEE = Schema(
    "get_committee_info",
    (
        Field("committee_size", default=0),
        Field("committee_power", kind="amount", default=0),
        Field("total_power", kind="amount", default=0),
        Field(
            "validators",
            default=[],
            list_cap=500,
            drop_first=True,
            item_schema=VALIDATOR,
        ),
        Field("protocol_versions", default={}),  # map<int32,double>: keys are strings
    ),
)

# group Transaction read — tx fields are already canonical (payload.canon_tx);
# no defaults: wire presence is the contract, a default would invent values.

TRANSACTION = Schema(
    "get_transaction",
    (
        Field("id"),
        Field("data"),
        Field("version"),
        Field("lock_time"),
        Field("value_nanopac"),
        Field("value_pac"),
        Field("fee_nanopac"),
        Field("fee_pac"),
        Field("payload_type"),
        Field("payload"),
        Field("memo"),
        Field("public_key"),
        Field("signature"),
        Field("block_height"),
        Field("confirmed"),
        Field("confirmations"),
        Field("block_time", kind="time"),
    ),
)

MEMPOOL = Schema(
    "get_mempool",
    (Field("txs", default=[], list_cap=MAX_POOL_LIMIT, drop_first=True),),
)

FEE = Schema(
    "estimate_fee",
    (
        Field("amount", kind="amount", default=0),
        Field("fee", kind="amount", default=0),
    ),
)

CHECK_TRANSACTION = Schema(
    "check_transaction",
    (
        Field("is_valid", default=False),  # false is omitempty on the wire
        Field("error_message", kind="untrusted"),
    ),
)

# group Utils — decode_raw_transaction reuses TRANSACTION: the decoded tx has
# no block facts and no defaults are declared, so their absence stays honest.

VERIFY_MESSAGE = Schema(
    "verify_message",
    (Field("is_valid", default=False),),  # false is omitempty on the wire
)

# Local decode, no node call: every field is built by the server from an
# input that passed the bech32m check.
DECODE_ADDRESS = Schema(
    "decode_address",
    (
        Field("address"),
        Field("valid"),
        Field("address_network"),
        Field("hrp"),
        Field("kind"),
        Field("type"),
        Field("type_number"),
        Field("hash_hex"),
        Field("matches_configured_network"),
    ),
)

# Third-party read (PactusScan): the producer wraps memos and checks
# identifiers before shaping, so the fields stay plain.
HISTORY = Schema(
    "get_address_history",
    (
        Field("source"),
        Field("source_url"),
        Field("address"),
        Field("page"),
        Field("pages"),
        Field("total"),
        Field("txs", default=[], drop_first=True),
    ),
)

# group Build + broadcast — decoded is canon_tx'd BEFORE assembly (memo wrapped,
# amounts paired) so it stays plain; raw is hex-bounded to 16 KiB so the 64 KiB
# cap never shrinks the hex.

BUILD_TX = Schema(
    "build_transaction",
    (
        Field("id"),
        Field("raw_transaction"),
        Field("decoded"),
    ),
)

# network is the configured PACTUS_NETWORK value (server-generated, plain):
# the answer says which network the transaction went to.
BROADCAST = Schema("broadcast_transaction", (Field("id"), Field("network")))
