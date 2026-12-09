# MCP Inspector manual checklist

Human run at each major step. **Not a gate.** The automated stdin test
(`tests/unit/test_stdio_hygiene.py`, in `make ci`) is the authority: it feeds
the real server a 2025-era `initialize` and a 2026-07-28 `server/discover`
sequence and asserts stdout is pure JSON-RPC with logs on stderr. This
checklist is the second pair of eyes — what an actual client sees.

## When to run

- At the 25-tool step (now shipped).
- At ship, before the registration recipe is handed out.

## Prerequisites

- Inside the devcontainer (the server is stdio; the inspector must run where
  the server runs).
- A localnet node up: `dev/node/start_localnet.sh` (or point at your own with
  `PACTUS_TEST_URL`).
- The MCP Inspector available. It is not installed yet: it is an npm package
  whose build needs install scripts, which this machine keeps off. That is a
  one-time, operator-approved exception (name it, allow it, say why — the
  `onlyBuiltDependencies` pattern). Until then: skip this checklist and rely
  on the automated test; do not install it silently.

## Steps

Env for every server start below:

```
PACTUS_JSONRPC_URL=http://127.0.0.1:8545 PACTUS_NETWORK=localnet
```

1. **List tools.** Open the inspector against
   `uv run python -m pactus_chain_mcp`. Expect **25 tools**: the 19 read
   tools, then the 5 builders and the env-gated broadcaster. Tool
   descriptions name the untrusted-text fields where chain text can appear
   (memo, moniker). On mainnet or testnet one more read tool appears by
   default: `get_address_history` (third-party PactusScan data; never on
   localnet; `PACTUS_ENABLE_ADDRESS_HISTORY=0` removes it).
2. **Call 3 tools.**
   - `get_chain_info` → `last_block_height` int > 0; power as a `_nanopac`
     string + `_pac` number.
   - `get_node_info` → `moniker` wrapped as `{"untrusted_text": "..."}`;
     `started_at_iso` present.
   - `get_block` with `height=2, verbosity=2` → the genesis batch transfer
     decoded (`payload_type=6`, sender = treasury), no wire `Payload` key.
3. **See one error rendered.** Call `get_transaction` with a 64-hex id that
   does not exist (e.g. `cd` × 32). Expect a model-readable failure —
   `Node error ... not found` — not a crash, not a stack trace, not empty
   output. Then call `get_chain_info` again: the server still answers
   (no poisoned state).
4. **Optional, only if the inspector speaks 2026-07-28:** walk the
   `server/discover` sequence. Compare what you see with
   `tests/unit/test_stdio_hygiene.py` — the automated test wins any
   disagreement, and the inspector's gap is a tooling note, not a defect.

## Record the result

One line per run in the notes of the session running it: date, what was
checked, the outcome, and the inspector version. A failed step is a
finding: fix the cause (or log the inspector gap), re-run, then continue.