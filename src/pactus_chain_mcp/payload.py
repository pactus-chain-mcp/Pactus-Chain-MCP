"""Canonical transaction shape, shared by every tx-carrying tool.

The v1.17.0 node emits the payload oneof NESTED with PascalCase wrapper keys
(`"Payload": {"BatchTransfer": {...}}`): the generated struct's oneof field
carries no json tag, so encoding/json uses the Go field names (settled from
transaction.pb.go + www/grpc/transaction.go at the pinned commit). This
module emits exactly one canonical shape for all consumers: flat snake_case,
wire presence mirrored (absent keys stay absent), amounts as
<name>_nanopac (exact string) + <name>_pac (number), memo and anchor
manifest_uri wrapped as untrusted.

A corrupt oneof (more than one key, unknown key, non-object body, a
payload_type that disagrees with the body) raises CorruptTransaction.
Single-tx tools fail closed on it; list tools drop the item and count it.
Errors never echo node bytes.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from pactus_chain_mcp.shaping import amount_pair, check_identifier, require_int, wrap_untrusted


class CorruptTransaction(ValueError):
    """The node sent a transaction that cannot be canonized without guessing."""


class UnsupportedTransaction(ValueError):
    """A canonical tx type the broadcast guard cannot account for: the
    guard cannot measure its spend and destinations."""


def _int(value: Any, field: str) -> int:
    """require_int, normalized to CorruptTransaction (shaping says ToolError)."""
    try:
        return require_int(value, field)
    except ToolError as exc:
        raise CorruptTransaction(str(exc)) from exc


# payload_type -> canonical name (types/tx/payload/payload.go, v1.17.0).
PAYLOAD_TYPES = {
    1: "transfer",
    2: "bond",
    3: "sortition",
    4: "unbond",
    5: "withdraw",
    6: "batch_transfer",
    7: "anchor",
}
_TYPE_BY_NAME = {name: num for num, name in PAYLOAD_TYPES.items()}
# Wire oneof wrapper keys -> canonical names (generated struct field names).
_WIRE_ONEOF = {
    "Transfer": "transfer",
    "Bond": "bond",
    "Sortition": "sortition",
    "Unbond": "unbond",
    "Withdraw": "withdraw",
    "BatchTransfer": "batch_transfer",
    "Anchor": "anchor",
}

# Per-payload field order and kinds, in canonical output order (transaction.proto).
# Kind letters: s string, n nanopac amount pair, i integer, b boolean,
# u untrusted wrap, r recipients list.
_PAYLOAD_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "transfer": (("sender", "s"), ("receiver", "s"), ("amount", "n")),
    "bond": (
        ("sender", "s"),
        ("receiver", "s"),
        ("stake", "n"),
        ("public_key", "s"),
        ("is_delegated", "b"),
        ("delegate_owner", "s"),
        ("delegate_share", "n"),
        ("delegate_expiry", "i"),
    ),
    "sortition": (("address", "s"), ("proof", "s")),
    "unbond": (("validator", "s"), ("delegate_owner", "s")),
    "withdraw": (("validator_address", "s"), ("account_address", "s"), ("amount", "n")),
    "batch_transfer": (("sender", "s"), ("recipients", "r")),
    "anchor": (
        ("sender", "s"),
        ("action", "i"),
        ("root_hash", "s"),
        ("manifest_uri", "u"),
        ("anchor_type", "i"),
        ("deposit", "n"),
    ),
}


def _extract_oneof(tx: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    wire = tx.get("Payload")
    if wire is not None:
        if not isinstance(wire, dict):
            raise CorruptTransaction("the payload oneof is not an object")
        if len(wire) != 1:
            raise CorruptTransaction("the payload oneof has more than one key")
        key, body = next(iter(wire.items()))
        name = _WIRE_ONEOF.get(key)
        if name is None:
            raise CorruptTransaction("unknown payload type on the wire")
        if not isinstance(body, dict):
            raise CorruptTransaction("the payload body is not an object")
        return name, body
    # Defensive fallback for a future flat encoder, in payload-type order.
    for name in PAYLOAD_TYPES.values():
        if name in tx:
            body = tx[name]
            if not isinstance(body, dict):
                raise CorruptTransaction("the payload body is not an object")
            return name, body
    return None


def _shape_payload(name: str, body: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, kind in _PAYLOAD_FIELDS[name]:
        if key not in body:
            continue
        value = body[key]
        if kind == "n":
            out[f"{key}_nanopac"], out[f"{key}_pac"] = amount_pair(_int(value, key))
        elif kind == "i":
            out[key] = _int(value, key)
        elif kind == "b":
            if not isinstance(value, bool):
                raise CorruptTransaction(f"{key} is not a boolean")
            out[key] = value
        elif kind == "u":
            out[key] = wrap_untrusted(value)
        elif kind == "r":
            out[key] = _shape_recipients(value)
        else:  # s: string pass-through (addresses, base64 root_hash, hex proof)
            if not isinstance(value, str):
                raise CorruptTransaction(f"{key} is not a string")
            out[key] = check_identifier(value)
    return out


def _shape_recipients(recipients: Any) -> list[dict[str, Any]]:
    if not isinstance(recipients, list):
        raise CorruptTransaction("recipients is not a list")
    shaped: list[dict[str, Any]] = []
    for i, recipient in enumerate(recipients):
        if not isinstance(recipient, dict):
            raise CorruptTransaction(f"recipient {i} is not an object")
        item: dict[str, Any] = {}
        if "receiver" in recipient:
            if not isinstance(recipient["receiver"], str):
                raise CorruptTransaction("recipients[].receiver is not a string")
            item["receiver"] = check_identifier(recipient["receiver"])
        if "amount" in recipient:
            item["amount_nanopac"], item["amount_pac"] = amount_pair(
                _int(recipient["amount"], "recipients[].amount")
            )
        shaped.append(item)
    return shaped


def canon_tx(tx: Any, *, confirm_defaults: bool = False) -> dict[str, Any]:
    """One canonical transaction; raises CorruptTransaction on corrupt data.

    confirm_defaults=True adds confirmed=false/confirmations=0 when the wire
    omits them (get_transaction, decode_raw_transaction); block and pool txs
    leave them absent — a block tx that is not confirmed yet is not a lie,
    it is just not said.
    """
    if not isinstance(tx, dict):
        raise CorruptTransaction("the transaction is not an object")
    out: dict[str, Any] = {}
    for key in ("id", "data"):
        if key in tx and isinstance(tx[key], str):
            out[key] = check_identifier(tx[key])
    for key in ("version", "lock_time"):
        if key in tx:
            out[key] = _int(tx[key], key)
    for key in ("value", "fee"):
        if key in tx:
            out[f"{key}_nanopac"], out[f"{key}_pac"] = amount_pair(_int(tx[key], key))
    if "payload_type" in tx:
        out["payload_type"] = _int(tx["payload_type"], "payload_type")
    oneof = _extract_oneof(tx)
    if oneof is not None:
        name, body = oneof
        if "payload_type" in out and out["payload_type"] != _TYPE_BY_NAME[name]:
            raise CorruptTransaction("payload_type does not match the payload body")
        out["payload"] = _shape_payload(name, body)
    if "memo" in tx and tx["memo"] is not None:
        out["memo"] = wrap_untrusted(tx["memo"])
    for key in ("public_key", "signature"):
        if key in tx and isinstance(tx[key], str):
            out[key] = check_identifier(tx[key])
    if "block_height" in tx:
        out["block_height"] = _int(tx["block_height"], "block_height")
    if "confirmed" in tx:
        confirmed = tx["confirmed"]
        if not isinstance(confirmed, bool):
            raise CorruptTransaction("confirmed is not a boolean")
        out["confirmed"] = confirmed
        out["confirmations"] = _int(tx.get("confirmations", 0), "confirmations")
    elif confirm_defaults:
        out["confirmed"] = False
        out["confirmations"] = 0
    return out


def canon_tx_list(txs: Any, *, confirm_defaults: bool = False) -> tuple[list[dict[str, Any]], int]:
    """(canonical txs, skipped count). Corrupt items are dropped, never fatal."""
    if not isinstance(txs, list):
        raise CorruptTransaction("the tx list is not a list")
    shaped: list[dict[str, Any]] = []
    skipped = 0
    for tx in txs:
        try:
            shaped.append(canon_tx(tx, confirm_defaults=confirm_defaults))
        except CorruptTransaction:
            skipped += 1
    return shaped, skipped


# --- broadcast spend guards ------------------------------------------------------


def _send_amount(value: Any, field: str) -> int:
    # Canonical amounts are exact strings (amount_pair); tolerate ints from a
    # lying node and refuse anything else — the guard must not guess.
    if isinstance(value, str):
        try:
            result = int(value)
        except ValueError:
            raise UnsupportedTransaction(f"unreadable amount in {field}") from None
        if result < 0 or str(result) != value:
            raise UnsupportedTransaction(f"unreadable amount in {field}")
        return result
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise UnsupportedTransaction(f"unreadable amount in {field}")


def extract_send(canon: dict[str, Any]) -> tuple[int, list[str]]:
    """(spend in nanopac including the fee, external destinations) of a
    canonical tx, for the broadcast spend guards.

    The fee counts: it is a real debit from the sender's balance, so the cap
    is "max this account can lose in one transaction". Unbond has no external
    destination (the stake returns to your own account after the
    unbonding period) and no fee. Committee-only types (sortition, anchor) and
    anything unreadable are UnsupportedTransaction: fail closed.
    """
    if not isinstance(canon, dict):
        raise UnsupportedTransaction("the decoded transaction is not an object")
    ptype = canon.get("payload_type")
    name = (
        PAYLOAD_TYPES.get(ptype) if isinstance(ptype, int) and not isinstance(ptype, bool) else None
    )
    payload = canon.get("payload")
    if name in ("sortition", "anchor") or name is None or not isinstance(payload, dict):
        raise UnsupportedTransaction(
            f"transaction type {ptype!r} is not a send the guards can measure"
        )
    outputs = 0
    destinations: list[str] = []
    if name == "transfer":
        outputs = _send_amount(payload.get("amount_nanopac"), "payload.amount_nanopac")
        dest = payload.get("receiver")
        if not isinstance(dest, str):
            raise UnsupportedTransaction("unreadable receiver")
        destinations = [dest]
    elif name == "batch_transfer":
        recipients = payload.get("recipients")
        if not isinstance(recipients, list) or not recipients:
            raise UnsupportedTransaction("unreadable batch recipients")
        for i, recipient in enumerate(recipients):
            if not isinstance(recipient, dict):
                raise UnsupportedTransaction(f"unreadable recipient {i}")
            outputs += _send_amount(recipient.get("amount_nanopac"), f"recipients[{i}].amount")
            dest = recipient.get("receiver")
            if not isinstance(dest, str):
                raise UnsupportedTransaction(f"unreadable recipient {i} receiver")
            destinations.append(dest)
    elif name == "bond":
        outputs = _send_amount(payload.get("stake_nanopac"), "payload.stake_nanopac")
        dest = payload.get("receiver")
        if not isinstance(dest, str):
            raise UnsupportedTransaction("unreadable bond receiver")
        destinations = [dest]
    elif name == "unbond":
        pass
    else:  # withdraw
        outputs = _send_amount(payload.get("amount_nanopac"), "payload.amount_nanopac")
        dest = payload.get("account_address")
        if not isinstance(dest, str):
            raise UnsupportedTransaction("unreadable withdraw account")
        destinations = [dest]
    return outputs + _send_amount(canon.get("fee_nanopac", 0), "fee_nanopac"), destinations
