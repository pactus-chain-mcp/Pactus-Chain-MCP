# Sending and mainnet

Everything on this page is for the full entry (all 25 tools); the
read-only entry has no send surface at all. The trust note (the README;
full form in `docs/security.md`) applies to every public endpoint used
here.

## The flow

The `build_*` tools return UNSIGNED raw transactions; `check_transaction`
validates a signed one without sending it; `broadcast_transaction` sends
it, if you turned it on. This server never holds a key and never signs —
signing happens outside, with the sender's own signer.

**Which node.** Point `PACTUS_JSONRPC_URL` at your own node
(`docs/own-node.md`), or — no node of your own needed — at a public
Pactus RPC: the testnet presets (`https://testnet1.pactus.org/jsonrpc`,
also `testnet2`/`testnet3`) for reads and test-coin sends, or the public
mainnet hosts (`docs/tools.md`, public presets) for reads only. Trap:
port 8545 on the testnet hosts is a MAINNET node (verified live on
testnet1; the self-check would refuse it under a `testnet` label anyway);
the JSON-RPC on those hosts is the `/jsonrpc` path on 443. Test coins: up
to 5 tPAC per day from the Pagu faucet (pagu.bot) or the Pactus
Discord/Telegram/WhatsApp, to a `tpc1...` address.

**Public endpoints are a third-party hop.** The startup self-check only
reads the network label the node reports — it is a mismatch check, not
authentication — and it verifies the network, not the version (the public
testnet currently runs 1.18.0-beta; the test suite verifies the 1.17.0
wire, and the flow was verified live on it). The endpoint is
the sole source of truth for validity and confirmation: it can lie or
withhold, so cross-check a committed tx on the explorer (or a second node).
So a broadcast-enabled server points at a public RPC for testnet work only:
at a known public MAINNET host the server refuses to start (a code check,
not prose — the known-host list is a floor, not a ceiling: a host not on it
is not refused by name). Mainnet broadcast still needs the second gate,
`PACTUS_ALLOW_MAINNET_BROADCAST=1`, and an own node.

**Turn broadcast on.** Set the gate in the SERVER's environment and
restart (e.g. `claude mcp add ... -e PACTUS_ENABLE_BROADCAST=1`, see
`docs/agents.md`). Unset keeps it off; any other value refuses startup.
Mainnet needs the second gate, `PACTUS_ALLOW_MAINNET_BROADCAST=1`, in
addition.

**The flow** (amounts in nanopac; 1 PAC = 10^9 nanopac):

1. `estimate_fee` `{"amount": N, "payload_type": 1}` — the node's fee
   estimate. Testnet may answer 0 (the consumptional model allows up to two
   zero-fee txs a day); paying at least the estimate is always safe.
2. `build_transfer` `{"sender", "receiver", "amount", "fee", "memo"}` —
   returns `{id, raw_transaction, decoded}`. `decoded` is the node's own
   decode of what you are about to sign: compare it before signing.
   `build_bond`, `build_unbond`, `build_withdraw`, `build_batch_transfer`
   are the same shape with their own params (the tools page:
   `docs/tools.md`).
3. Sign `raw_transaction` with the sender's key, outside this server. The
   `id` does not change when you sign (it is the blake2b-256 of the raw
   minus its leading flag byte) — the node dedupes by it. A reference
   signer for the wire framing lives in this repo's tests
   (`dev/probe.py`, `sign_tx` in `tests/integration/conftest.py`). It is
   test-only and unaudited: for real funds sign with your own wallet or a
   hardware signer, and on testnet use a throwaway key that never goes
   into the repo.
4. `check_transaction` `{"raw_transaction": <signed hex>}` —
   `{is_valid, error_message}`. Checks without sending; nothing commits.
5. `broadcast_transaction` `{"raw_transaction": <signed hex>, "confirm":
   true}` — returns the node's `{id}` plus `network`: the configured
   `PACTUS_NETWORK` value, so the answer says which network the tx went to.
6. `get_mempool` shows the tx while it is pending; `get_transaction`
   `{"id": ..., "verbosity": 1}` answers "not found" until a block carries
   it, then returns the committed shape (`block_height`, `confirmed`,
   `confirmations`). Poll it.

## The guards

Checked in this order; all fail closed:

1. Gate off → `refused:disabled`; mainnet without the second gate →
   `refused:mainnet`; mainnet without a spending cap →
   `refused:missing-cap` (naming `PACTUS_BROADCAST_MAX_NANOPAC` — there is
   no unlimited fallback); not even-length hex → `refused:hex`; `confirm`
   false → `refused:confirm`, WITHOUT calling the node. The error says to
   `decode_raw_transaction` the same hex first, then call again with
   `confirm: true` — the trap a steered model is not meant to clear.
2. At most 1 broadcast per 60 s on this server → `refused:rate-limit`; any
   attempt that reached this step burns the window, answered or not.
3. The node's decode of THIS hex — the exact string that would be
   broadcast; no amount or destination the model supplies is ever trusted:
   - a tx type the guards cannot account for (sortition, anchor, unknown)
     while any guard is active → `refused:unsupported`;
   - total spend (outputs plus fee) over the per-tx cap → `refused:over-cap`;
   - the daily total plus this spend over the daily cap → `refused:daily-cap`;
     a missing, unreadable or corrupt daily-state file WITH the cap active,
     or a daily-state lock that cannot be taken,
     also refuses → `refused:daily-state` — it is never reset to zero
     silently and the send is refused before it reaches the node;
   - a destination not in the allowlist → `refused:allowlist` (naming the
     address).
4. The node's answer: refused → `node-error` (a fixed category message; the
   node's own text goes to the server log only); accepted → `allowed` — and
   only then is the daily total increased (a refused tx consumes no budget).

## Audit outcomes

Every attempt appends one line to the persistent audit file
`<state dir>/broadcast_audit.log` AND one stderr line — numbers and fixed
words only, never the payload, never node text:
`broadcast_transaction: outcome=<r> txid=<id or -> network=<net>`, `<r>` one
of `refused:not-ready`, `refused:disabled`, `refused:mainnet`,
`refused:missing-cap`, `refused:hex`, `refused:confirm`,
`refused:rate-limit`, `refused:decode`, `refused:unsupported`,
`refused:over-cap`, `refused:daily-state`, `refused:daily-cap`,
`refused:allowlist`, `node-error`, `allowed`.

The returned `id` is the node's answer, format-checked, not independently
verified — and on a public endpoint the check and the poll share its
trust: cross-check the committed tx on the explorer (or a second node).

## Mainnet

Everything that sends on mainnet is off until you turn it on, and each
switch is yours:

- **Two gates, both deliberate.** `PACTUS_ENABLE_BROADCAST=1` in the
  server's environment, plus `PACTUS_ALLOW_MAINNET_BROADCAST=1`. Unset
  keeps both off; any other value refuses startup. A model cannot set the
  server's environment.
- **A spending cap, mandatory.** On mainnet, `PACTUS_BROADCAST_MAX_NANOPAC`
  must be set, or every broadcast is refused naming the variable. There is
  deliberately no unlimited fallback.
- **Your node for sending.** `PACTUS_NETWORK=mainnet` with broadcast on
  means a mainnet node you run or operate; at a known public mainnet host
  the server refuses to start (the public path is read-only — see the
  README). No official public mainnet JSON-RPC is documented.
- **The signer is you.** The server never signs and holds no key. Every
  broadcast is a transaction YOUR wallet (for mainnet: your own wallet or a
  hardware signer — not the test-only reference signer in this repo)
  signed. A steered AI cannot move your mainnet funds without a signature
  you made, and you see the decoded transaction (`decoded` from `build_*`,
  or `decode_raw_transaction`) before you sign it.
- **The spend guards** — per-tx cap (outputs + fee, from the node's decode
  of the exact hex broadcast), destination allowlist, file-backed daily
  cap, 1 per 60 s, persistent audit file — apply on every network where you
  turn broadcast on (guard list above).
- **Shared daily cap across servers.** The daily cap lives in
  `<state dir>/broadcast_daily_<network>.json` (default `local/`) and is
  guarded by a cross-process lock: several broadcast-enabled servers on the
  same state folder are serialized, so the daily total counts every one of
  them — the cap cannot be split across processes. Deleting the state file
  removes the spend history — the next send starts at zero again.

## Test the guards yourself

No code reading needed: set the environment, restart the server, make the
call, expect the string. (Use testnet and throwaway coins for items 2-6.)

1. **Off by default.** No broadcast vars set. `broadcast_transaction` with
   any even-length hex and `confirm: true` →
   `Broadcast is disabled: set PACTUS_ENABLE_BROADCAST=1 in this server's environment and restart.`
2. **Mainnet without a cap.** `PACTUS_NETWORK=mainnet`, both gates `=1`, no
   `PACTUS_BROADCAST_MAX_NANOPAC`. Any broadcast →
   `Mainnet broadcast requires a spending cap: set PACTUS_BROADCAST_MAX_NANOPAC (integer nanopac) in this server's environment and restart. There is deliberately no unlimited fallback.`
3. **Over the cap.** `PACTUS_ENABLE_BROADCAST=1`,
   `PACTUS_BROADCAST_MAX_NANOPAC=100000000` (0.1 PAC). Build a transfer of
   `amount: 1000000000` with `fee: 10000000` (spend 1,010,000,000), sign it
   outside the server, broadcast with `confirm: true` →
   `Spending cap: this transaction costs 1010000000 nanopac (outputs plus fee); the cap is 100000000 nanopac. To spend more, raise PACTUS_BROADCAST_MAX_NANOPAC and restart.`
4. **Off the allowlist.** `PACTUS_ENABLE_BROADCAST=1`,
   `PACTUS_BROADCAST_ALLOW_ADDRESSES=<one of your addresses>`. A within-cap
   send to ANY other address →
   `Destination allowlist: <that address> is not in PACTUS_BROADCAST_ALLOW_ADDRESSES. Add the address and restart, or sign and send this transaction without this server.`
5. **Daily cap, and it survives a restart.** `PACTUS_ENABLE_BROADCAST=1`,
   `PACTUS_BROADCAST_DAILY_MAX_NANOPAC=<X>`, `X` = the spend of a send you
   can make. Send 1 (spend X) commits. Send 2 (any spend) →
   `Daily spending cap: <X> nanopac already spent today; this transaction adds <spend> of the <X> nanopac daily cap. The total resets at UTC midnight.`
   Restart the server (same `PACTUS_BROADCAST_STATE_DIR`) and try send 2
   again: the same refusal — the state file survived the restart.
6. **One per 60 s.** `PACTUS_ENABLE_BROADCAST=1`. Two broadcasts within 60 s;
   the second →
   `Rate limited: at most 1 broadcast per 60 s on this server; this window's earlier attempt counted, answered or not. Try again shortly.`
7. **Read limit.** `PACTUS_READ_CALLS_PER_MINUTE=12`. Ten rapid read calls
   (the burst) pass; the next →
   `Slow down: retry in N seconds.` (N is at least 1; 12/min means one token
   every 5 s). `0` turns the limit off. The broadcaster is not affected by a
   drained read bucket (item 6 still applies to it).