# For AI agents

Copy-paste-ready commands, tested in the Linux dev container. On Windows,
use the same entry points with the Windows python path
(`C:\pactus-venv\Scripts\python.exe` — verified there via the console
script).

All of these start zero-config on the public mainnet (reads only); the
network is named in the session instructions the client shows the AI, in
the startup line and in `get_node_info`. For testnet practice set
`PACTUS_JSONRPC_URL=https://testnet1.pactus.org/jsonrpc` and
`PACTUS_NETWORK=testnet` (`docs/tools.md`, public presets). Point at your
own node with `PACTUS_JSONRPC_URL` + `PACTUS_NETWORK` (`docs/tools.md`,
settings).

**From a repo checkout:**

```sh
cd <repo>
uv sync
.venv/bin/python -m pactus_chain_mcp.readonly
```

**From a built wheel** (rebuild with `uv build --out-dir dist` first; the
`dist/` artifacts are gitignored):

```sh
uv tool install ./dist/pactus_chain_mcp-0.1.1-py3-none-any.whl
pactus-chain-mcp-readonly
```

**Some clients read a project-level JSON config file.** Keep that file
out of git:

```json
{
  "mcp": {
    "pactus-readonly": {
      "type": "local",
      "command": ["<repo>/.venv/bin/python", "-m", "pactus_chain_mcp.readonly"],
      "enabled": true
    }
  }
}
```

**Claude Code** (from the repo root; testnet preset — for mainnet use
`bootstrap1.pactus.org` and `mainnet`):

```sh
claude mcp add pactus-chain \
  -e PACTUS_JSONRPC_URL=https://testnet1.pactus.org/jsonrpc \
  -e PACTUS_NETWORK=testnet \
  -- .venv/bin/python -m pactus_chain_mcp
```

Read-only entry point, zero config:

```sh
claude mcp add pactus-chain-readonly -- .venv/bin/python -m pactus_chain_mcp.readonly
```

**Cursor** (optional): the same `mcpServers` block as the client configs,
in `.cursor/mcp.json` at the repo root.

If the node asks for credentials, add `PACTUS_AUTH_USER` and
`PACTUS_AUTH_PASS` to the env block (or the `-e` flags).