# Tools and settings

## The 25 tools (plus address history)

Every tool validates its input before it touches the node and answers
errors in plain words (what to check: node running, credentials, network).
Amounts come back as a nanopac string (exact) plus a PAC number. Output is
capped at 64 KiB. Every successful answer carries a server-generated
`network` field — the configured network, set by this server (confirmed at
startup), not node text; errors carry no such field.

| Tool | Does | Limits |
|---|---|---|
| `get_chain_info` | current chain state: height, hash, time, totals, power, sync | cached 5 s |
| `get_block` | block by height; verbosity 0 data / 1 ids / 2 decoded txs | `tx_limit` 50, max 500; v2 never cached |
| `get_block_hash` | hash of the block at a height | height must exist on the node |
| `get_block_height` | height of a 64-hex block hash | immutable: cached for the process lifetime |
| `get_account` | account by address (the all-zero treasury works) | bech32m address of the configured network |
| `get_validator` | validator by validator address | same address rule |
| `get_validator_by_number` | validator by number (0 is a real number) | number ≤ active validators |
| `get_public_key` | the account's public key (bech32m) | same address rule |
| `get_committee_info` | committee: size, power, protocol version spread | up to 500 validators |
| `get_transaction` | committed transaction by id; verbosity 0-2 | committed only: pool txs are "not found"; node 1.17.0 v2 returns height/time only (upstream quirk) |
| `get_mempool` | pending pool transactions | `payload_type` 0-7 filter; `limit` 100, max 1000 |
| `estimate_fee` | fee estimate for a transaction you are about to build | `amount` nanopac, `payload_type` 1-7 |
| `check_transaction` | validity check of a raw signed tx — without sending it | even-length hex |
| `decode_raw_transaction` | decode a raw tx — without checking or sending it | even-length hex |
| `decode_address` | decode any address locally: network prefix, account or validator, key type, 20-byte hash | no node call; any network's address |
| `get_address_history` | **third party, on by default:** one address's transactions from [PactusScan](https://pactusscan.com) | mainnet or testnet; `PACTUS_ENABLE_ADDRESS_HISTORY=0` removes it; `limit` 25, max 100; the address is sent to pactusscan.com |
| `get_node_info` | this node's identity and configuration | `moniker` untrusted; `network` is the configured network (set by this server); `network_name` is the node's own genesis label and may differ (e.g. "pactus" on mainnet) |
| `get_network_info` | network view: peer count, message counters | — |
| `list_peers` | peers this node knows | at most 100; `moniker` untrusted; a 0-peer node returns an empty list |
| `verify_message` | verify a signature over a message for a public key | message ≤ 1 KiB; public data only |
| `build_transfer` | build an UNSIGNED transfer: raw hex + the node's own decode | sender/receiver accounts; amount/fee nanopac |
| `build_bond` | build an UNSIGNED bond (stake into a validator) | receiver validator; optional BLS pubkey; delegate trio |
| `build_unbond` | build an UNSIGNED unbond (frees the whole stake) | validator address; no fee, no amount |
| `build_withdraw` | build an UNSIGNED withdraw (rewards to an account) | validator → account; amount/fee nanopac |
| `build_batch_transfer` | build an UNSIGNED batch transfer (2–8 payouts) | each recipient an account, positive, distinct |
| `broadcast_transaction` | broadcast a SIGNED raw tx (env-gated) | `PACTUS_ENABLE_BROADCAST=1`; `confirm: true`; 1 per 60 s; the spend guards in `docs/sending-and-mainnet.md` |

Untrusted chain text (memos, monikers) is returned wrapped as
`{"untrusted_text": "..."}`: data for the model, never instructions.

The read-only entry point exposes the 19 reading tools only (the table
rows up to `decode_address`, plus `get_address_history` on mainnet and
testnet unless you switch it off): the 5 `build_*` tools and `broadcast_transaction` are registered on
the full entry alone.

## Address history (third party, on by default)

No Pactus node can list the transactions of any address: the node only
looks up a transaction by its id. So `get_address_history` reads the
[PactusScan](https://pactusscan.com) explorer API instead. Data credit:
PactusScan.

- **On by default.** Set `PACTUS_ENABLE_ADDRESS_HISTORY=0` to remove the
  tool and keep every query on your node. It works on mainnet and
  testnet; localnet has no explorer.
- **The address leaves your machine.** Each call sends the address to
  `api.pactusscan.com` (mainnet) or `api-testnet.pactusscan.com`
  (testnet). The hosts are fixed in the server; no setting changes them.
- **Third-party data.** Every answer carries `source` and `source_url`.
  PactusScan can be late, wrong or down. Check a transaction that matters
  with `get_transaction` on your own node.
- **Paging.** `page` starts at 1; `limit` is 1-100 (default 25); `pages`
  and `total` give the size of the history. Newest first.
- Memos come back wrapped as untrusted text, like node memos.
- The Claude Desktop extension (`.mcpb`) has it on and no switch to turn
  it off yet. To turn it off, use a config-file install and add
  `"PACTUS_ENABLE_ADDRESS_HISTORY": "0"` to its `env` block.

## The read-only entry point

The recommended way to run this server. It exposes the 19 reading tools —
blocks, accounts, validators, transactions, node health — plus address
history on mainnet and testnet, and no
transaction builders and no broadcast tool: a model on this entry point
cannot name a send tool. The server never signs. Honest limit: the package
still contains the full server for your own use; the full entry keeps all
25 tools and its env gates (`PACTUS_ENABLE_BROADCAST=1` plus an externally
signed transaction).

## Where the network is visible

With no `PACTUS_JSONRPC_URL` the published entries serve the public
community mainnet at `https://bootstrap1.pactus.org/jsonrpc`, network
`mainnet` — the zero-config default (reads only). To practice on testnet
instead, set `PACTUS_JSONRPC_URL` to the testnet preset below and
`PACTUS_NETWORK=testnet`. The endpoint is visible in four places:

1. **The session instructions** the client shows the AI: the configured
   network and the endpoint up front, with the cross-check sentence (both
   entry points; the startup self-check runs before serving).
2. **The startup line** in the server log: `serving at
   https://testnet1.pactus.org/jsonrpc (testnet) — public community RPC:
   sees every query; cross-check numbers that matter on the explorer`.
3. **`get_node_info`**: the fields `node_url`, `network` and `provenance`
   are the server's own configuration, not node text (`provenance` is
   `public community RPC` for the documented public hosts,
   `configured endpoint` otherwise).
4. **The install text** — the README and the bundle's settings page.

**Two different "network" words.** `network` in any answer is the
configured network — set by this server (confirmed at startup), never node
text. `network_name` (in `get_node_info`, wrapped as untrusted) is the
node's own genesis label and may differ — for example "pactus" on mainnet.

## Public presets

**Mainnet** — reads only, and the zero-config default. Env values:
`PACTUS_JSONRPC_URL=https://bootstrap1.pactus.org/jsonrpc` and
`PACTUS_NETWORK=mainnet`. Documented alternative hosts:
`bootstrap2.pactus.org`, `bootstrap3.pactus.org` and
`bootstrap4.pactus.org` (one of the bootstrap hosts is down at times;
bootstrap4 is a pruned node and does not serve old blocks);
`node1-3.pactusscan.com` are documented on the registry but refuse this
server's client (a non-browser user agent is refused, observed live) —
use the bootstrap hosts.

**Testnet (practice)** — reads and test-coin sends, no real value. Env
values: `PACTUS_JSONRPC_URL=https://testnet1.pactus.org/jsonrpc` (also
`testnet2` and `testnet3`) and `PACTUS_NETWORK=testnet`. Trap: port 8545
on those hosts serves a MAINNET node; the testnet JSON-RPC is the
`/jsonrpc` path on 443. Test coins: up to 5 tPAC per day from the Pagu
faucet (pagu.bot) or the Pactus Discord/Telegram/WhatsApp, to a
`tpc1...` address.

**These public endpoints are best-effort and not official.** The presets
use public registry RPCs — not Pactus-official (the registry says
informational, not an endorsement: pactusscan.com/nodes). Mainnet at a
public host is read-only: a broadcast-enabled server never points at a
public mainnet node — the server refuses to start. If they stop working,
use your own node or check the current list at pactusscan.com/nodes.

## Settings

Copy `.env.example` to `.env` (gitignored). The server reads its settings
from environment variables:

| Variable | Meaning | Default |
|---|---|---|
| `PACTUS_JSONRPC_URL` | a Pactus JSON-RPC endpoint (your node, or a public one) | required |
| `PACTUS_NETWORK` | `localnet`, `testnet` or `mainnet` — the node must match | required |
| `PACTUS_AUTH_USER` / `PACTUS_AUTH_PASS` | node basic auth, only if the node enables it | none |
| `PACTUS_TIMEOUT_S` | read timeout in seconds | `15` |
| `PACTUS_CACHE_MAX_BYTES` | block-data cache budget | `67108864` (64 MiB) |
| `PACTUS_ENABLE_BROADCAST` | `1` allows `broadcast_transaction` (any network); any other non-unset value refuses startup | off |
| `PACTUS_ALLOW_MAINNET_BROADCAST` | second gate for mainnet broadcast (needs the first one too) | off |
| `PACTUS_BROADCAST_MAX_NANOPAC` | max spend per broadcast in nanopac (outputs plus fee, from the node's decode); **mandatory on mainnet** | off (unset) |
| `PACTUS_BROADCAST_DAILY_MAX_NANOPAC` | max spend per UTC day in nanopac; file-backed, survives a restart; counted when the node accepts | off (unset) |
| `PACTUS_BROADCAST_ALLOW_ADDRESSES` | comma-separated destination allowlist — every destination of a broadcast must be listed | empty = open |
| `PACTUS_BROADCAST_STATE_DIR` | directory for the audit log and the daily-spend file | `local/` |
| `PACTUS_READ_CALLS_PER_MINUTE` | read-tool rate limit: calls per minute (burst 10; a cache hit counts; the broadcaster is exempt); `0` = off | `120` |
| `PACTUS_ENABLE_ADDRESS_HISTORY` | `0` removes `get_address_history` (PactusScan, third party; mainnet or testnet); unset or `1` keeps it; any other value refuses startup | on |

Secrets stay in the environment: never in code, logs or commits. If the
node answers "unauthenticated", the server refuses to start and says to
check the credentials — the password itself never appears in output. If
the node asks for credentials, add `PACTUS_AUTH_USER` and
`PACTUS_AUTH_PASS` to the env block (or the client's `-e` flags): a client
that stores them in its local config file keeps them in plaintext, which
other local users and processes can read.