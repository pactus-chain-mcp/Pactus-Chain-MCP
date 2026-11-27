# Develop

## Supported node and stack

Supported node: Pactus 1.17.x (what the test suite verifies; the public
testnet currently runs 1.18.0-beta — the flow was verified live on it, see
`docs/sending-and-mainnet.md`). Stack: Python 3.11+, `mcp` 2.3.0, stdio
transport.

## Commands

```sh
uv sync      # create the venv from uv.lock (all deps pinned)
make ci      # format check + lint + typecheck + dependency audit + tests; must be green
make test-fast   # unit layer only (no Docker; what pre-commit runs)
```

Single gates: `make format`, `make format-check`, `make lint`,
`make typecheck`, `make audit`, `make test`. `ci`/`test` include the
integration layer, which starts throwaway localnet nodes in Docker (or
reuses `PACTUS_TEST_URL`); with neither available it skips itself and the
rest of the gate still runs.

## Git hooks

Git hooks (`.githooks/`) run the fast checks on commit and `ci` on push.
Activate once per clone: `git config core.hooksPath .githooks`
(already set in this working copy).

## Layout

- `src/pactus_chain_mcp/` — the package
- `tests/unit/` — unit + abuse suites (pre-commit runs these via `make test-fast`)
- `tests/integration/` — the 24-tool layer against throwaway Docker localnet nodes (`ci`/pre-push)
- `dev/` — node tooling (`dev/node/` start scripts + config gate), probe, fixtures (tracked — the integration-test truth)
- `local/` — node data dirs (gitignored)
- `docs/` — the detail pages this repo's README links to