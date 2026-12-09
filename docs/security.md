# Security and known limits

## The full trust note

The server trusts the node you point it at for every number it reports:
the startup check confirms the node CLAIMS your network — a label check,
not proof it is honest. A public node can lie, withhold old data, change
version or go down at any time, and it sees every query you send. For
anything that matters (a balance, a committed transaction), check the
explorer first — mainnet at pactusscan.com, testnet at
phoenix.pactusscan.com.

The presets use public registry RPCs — not Pactus-official (the registry
says informational, not an endorsement: pactusscan.com/nodes). Mainnet at
a public host is read-only: a broadcast-enabled server never points at a
public mainnet node — the server refuses to start.

## Security

- **The read-only entry point exposes no send tool.** It registers the 19
  reading tools (plus address history, see below) only: the unsigned-tx builders and `broadcast_transaction`
  are not in its tool list, so a steered model cannot name them. The
  package still contains the full server for your own use — the full entry
  keeps all 25 tools and its env gates.
- **The server never signs.** The 5 builder tools return UNSIGNED
  transactions; `broadcast_transaction` sends only what you signed
  outside, and only when `PACTUS_ENABLE_BROADCAST=1` is set in the server's
  environment (mainnet needs `PACTUS_ALLOW_MAINNET_BROADCAST=1` too). No
  wallet access, no keys on this server.
- **Spending is capped and allowlisted.** On mainnet the per-tx cap is
  mandatory (no unlimited fallback). The per-tx cap, the daily cap and the
  destination allowlist are decided on the NODE's decode of the exact
  signed hex that is broadcast — never on a parameter the model supplies.
  Every attempt, allowed or refused, is appended to a persistent audit file
  (numbers and fixed words only, never the payload).
- **Fail-closed startup.** Before serving, the server checks the endpoint
  answers as a Pactus JSON-RPC node of the named network (it reads the
  label the node reports — a mismatch check, not authentication; mainnet
  nodes omit the label, so on mainnet the answer must carry the chain
  proof instead — both numbers real, or startup is refused). Wrong URL,
  dead node or missing credentials: it exits, nothing is served.
- **Secrets in the environment only.** `.env` is gitignored; credentials
  never reach logs or error text (tested, including the refusal path).
- **No proxy.** Node traffic goes straight to the configured URL; your
  `HTTP_PROXY` environment is ignored by design.
- **Marked untrusted text.** Every free-text field the node reports
  (monikers, memos, names, peer data — the full list is enforced by a
  registry test) arrives wrapped as `{"untrusted_text": "..."}`: data for
  the model, never instructions. Hashes, addresses, keys, transaction ids
  and hex fields pass through plain only when they are letters and digits
  (plus base64 `+/=`); any other value arrives wrapped the same way.
  Network metric maps pass only with plain-name keys and number values,
  otherwise the whole map arrives wrapped. A peer's network address is
  free-form (`/ip4/…/tcp/…`) and passes through plain.
- **Node errors are fixed categories.** A node's error text never reaches
  the model: it only chooses one of four fixed messages (not found /
  invalid input / already submitted / unknown). The full original goes to
  the server log, where you read it — a compromised node cannot
  steer the AI through the error channel.
- **Address history is on by default, and it is a third party.**
  `get_address_history` is registered on mainnet and testnet unless you
  set `PACTUS_ENABLE_ADDRESS_HISTORY=0`. It is the one tool that talks to a
  host other than your node: the PactusScan explorer API. Each call sends
  the address to that host. The host is fixed in code per network (no
  setting can point it elsewhere), redirects are not followed, the answer
  is read in a capped stream (1 MiB), every number must be a real integer
  or the whole answer is refused, memos arrive wrapped as untrusted text,
  and PactusScan's own error text never reaches the model. Every answer
  names its source. PactusScan can still be wrong or omit transactions:
  check one that matters with `get_transaction` on your node.
- **Read rate limit.** Read tools draw from a token bucket (default 120
  calls/minute, burst 10; a cache hit counts too); the broadcaster keeps
  its own 1-per-60-s gate. `PACTUS_READ_CALLS_PER_MINUTE=0` turns the limit
  off.
- **Capped.** Node responses over 16 MiB are refused; tool output over
  64 KiB is shrunk; lists are limited.
- **Vetted dependencies.** Every locked package was checked for publisher,
  age, install scripts and licence; all pins are exact; the dependency
  audit is clean. The eight direct dependencies are pinned exactly in the
  wheel metadata; their transitive closure is locked by `uv.lock` on the
  `uv sync` and bundle paths, and a bare `uvx`/`pip` install of the wheel
resolves it from the index within the declared ranges (a documented
   residual). Install scripts are disabled on the build machine (a setting
   there, not a guard in this repo: a clone on another machine has no
   such rule).
- **Download integrity on the uv channels.** uv computes a SHA-256 for
  every downloaded archive and verifies it against the hashes the index
  published before the file is cached or installed; a locked install also
  verifies against the `uv.lock` digests (checked in the uv source). The
  check proves the file matches the index, not that the publisher is
  trustworthy — the same residual PyPI states for its checksums.

## Known limits (v1)

- **Windows ARM64 (the zero-install Claude Desktop path).** The MCPB
  bundle's `uv` runtime is blocked on ARM64 Windows by a Claude Desktop
  uv-download checksum bug (upstream mcpb issue #203; no fix reported in
  the issue yet). The bundle's `win32` platform token
  cannot express x64-only, so the caveat is this statement. Workaround:
  install uv yourself (`winget install --id=astral-sh.uv -e`) — the client
  prefers a system uv over its bundled download.
- **Pruned nodes:** a pruned node keeps only the blocks above its
  `pruning_height`. A block at or below it is refused with a "pruned"
  message, and no call goes to the node. An old transaction comes back
  "not found" with a note that the node is pruned: a pruned node gives the
  same answer for a transaction that never existed, so the server cannot
  tell the two apart.
- **Address history is third-party data.** `get_address_history` (on by
  default) shows what PactusScan reports, not what your node knows. It
  needs PactusScan to be up, and it has no localnet support.
- **You run the server; this repo ships no hosted one.** It talks to any
  Pactus JSON-RPC node you point it at — your own or a public testnet RPC
  (`docs/sending-and-mainnet.md`).
- **Platform coverage.** The full check suite (unit + integration, the
  guards, the live presets) runs on Linux. On a Windows 11 machine
  (PowerShell, Claude Desktop): the server starts, the unit layer passes
  (one POSIX-only lock test skips there), Ctrl+C exits quietly, the
  `.mcpb` installs in Claude Desktop (Settings, Desktop app, Extensions)
  and a live chat answered a chain question — the answer named the
  network — and mainnet reads answered on every one of the 18 reading
  tools of v0.1.0.
  Still untested: pointing the extension at another host through its
  settings page, Cursor, and the own-node setup (Docker + the repo's shell
  scripts). The spend lock's cross-process
  behavior is proven on both platforms by the lost-updates test (the lock
  uses the standard library's
  `fcntl` on POSIX and `msvcrt` on Windows, imported only when a guarded
  send starts, and a test keeps the import chain free of `fcntl`). Stdio
  encoding: the server forces piped stdout/stderr to UTF-8 at startup; a
  Windows pipe would otherwise use the locale code page, where the startup
  line's em dash is not valid UTF-8. The console view is unchanged. One
  platform difference: on Windows the lock wait is bounded (~10 s, a
  standard-library limit) — a second server waiting on a slow send is
  refused, never double-sent.
- **The own-node start scripts have a timing gap between the config hash
  check and the daemon start.** The gate validates the config and prints
  its sha256; inside the node container the script re-checks that hash
  (`sha256sum -c`) and only then starts the daemon. Between the check
  passing and the daemon reading the file, a process with local write
  access to the config file can swap in another config, and the node
  starts with the swapped bytes. What an attacker needs: local write
  access to the config file — the host-side file the container mounts, or
  another process on that mount. The gate still refuses every unhardened
  config on the normal path; this window is a local-actor residual, not a
  remote one.
- **Broadcast is gated, signing is not the server's job:** building and
  checking unsigned data is always available; sending needs
  `PACTUS_ENABLE_BROADCAST=1` in the server's environment (plus
  `PACTUS_ALLOW_MAINNET_BROADCAST=1` on mainnet) and an EXTERNALLY SIGNED
  transaction — this server never holds a key or signs.
- **Testnet and localnet addresses look identical.** Both use the `tpc1...`
  prefix, so the startup check protects the NODE you point at (it refuses a
  `PACTUS_NETWORK` that mismatches the node's reported `chain_type`), but
  the server cannot tell which network an ADDRESS comes from: a localnet
  address passes validation on a testnet server, and a read of it simply
  finds nothing (a send of it, with broadcast on, would go to that address
  ON TESTNET). Mainnet is separate: a different `pc1...` prefix plus the
  second gate.
- **`get_transaction` verbosity 2** on node 1.17.0 returns only
  `block_height`/`block_time` (an upstream wire quirk, kept for
  compatibility).
- **The spend guards trust the node's decode.** The caps and the allowlist
  are decided on the node's decode of the signed hex: a lying node could
  understate a spend or a destination. The signer is the final boundary —
  you see the decoded transaction before you sign it, and the audit file
  records every attempt.
- **The daily total can undercount.** It grows when the node's acceptance
  answer arrives. If that answer is lost in transit, or the state file
  cannot be written, a send can happen without the total counting it, and
  later sends that day pass against a stale total. The server log and audit
  file record the attempt, so you can match it on the explorer; inspect the
  state file, or delete it to start a fresh history. Same trust boundary as
  the decode: an actor that can drop the answer or stop the write already
  sits between the server and the node.
- **A node that stops reporting its network label.** Mainnet nodes omit
  the chain label on the wire, so the startup check accepts an omitted
  label as mainnet when the answer also carries the chain proof (block
  height and validator count, both real numbers). The plain consequence: a
  degraded or lying testnet node that omits the label but keeps those
  numbers passes the check under a mainnet label. The check is a mismatch
  check, not identity — the address prefix (`pc1` vs `tpc1`) bounds the
  address tools, and the trust note tells you to cross-check numbers that
  matter on the explorer.
- **The public-host broadcast refusal is a floor, not a wall.** It covers
  the KNOWN public mainnet hosts by name. Two plain gaps: the same host
  reached by its IP address is not refused (registry addresses rotate, so
  pinning them would go stale), and a public host added to the registry
  after this list was written is not refused. It stops a misconfigured
  setup, not a determined user — the two gates and the trust note
  remain the stops there.
- **The read rate limit is per server process.** Two servers mean two
  budgets; the limit does not coordinate across them. The 1-per-60-s
  broadcast limit is per process too; the daily cap is shared.
- **The network check runs once, at startup.** If the node behind the URL
  is swapped later (a re-pointed DNS name, a restarted node on another
  network), the running server does not notice. Restart the server after
  any change to the node it talks to.
- **Off mainnet, no cap means no spend guard.** On testnet or localnet,
  with broadcasting on and no cap or allowlist set, a signed transaction
  is sent as-is: it is not decoded and not measured. Set
  `PACTUS_BROADCAST_MAX_NANOPAC` (or an allowlist) to turn the guards on
  there too.