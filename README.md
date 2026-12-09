# Pactus Chain MCP

An MCP server for the Pactus blockchain. Connect it to an AI client —
Claude Desktop, Claude Code or Cursor — and ask about the chain: blocks,
accounts, validators, transactions, node health. With no settings the
server reads **mainnet**; testnet is the practice option. The server never
signs and holds no wallet.

**Read this before you install.** The server trusts the node you point it
at for every number it reports. The startup check confirms the node says
it is your network — a label check, not proof the node is honest. A
public node can lie, withhold old data, change version or go down at any
time, and it sees every query you send. For anything that matters — a
balance, a committed transaction — check the explorer first: mainnet at
pactusscan.com, testnet at phoenix.pactusscan.com. The full trust notes
and [Known limits](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/security.md)
live in the repo docs.

## Try it in 5 minutes (Windows)

Verified on a Windows 11 machine with Claude Desktop (the free plan
works).

1. Install Claude Desktop if you do not have it.
2. Get the `.mcpb` file — the one-file install — from the
   [releases page](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/releases).
3. Claude Desktop: Settings → Desktop app → Extensions → install the
   `.mcpb` file. Keep the default endpoint.
4. `pactus-chain` shows as Running.
5. Ask: "What is the current Pactus block height?" The AI answers and
   names the network.

Use Chat mode. In Claude Desktop's Code mode, Claude may not call the
extension and may answer from memory. There, add the server to Claude
Code (see [AI agent commands](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/agents.md))
or tell Claude to use the pactus-chain tools.

With no settings the server reads the public mainnet at
`https://bootstrap1.pactus.org/jsonrpc`. Compare the answer with
pactusscan.com.

**If it shows as stopped.** The default host may be down. In the
extension's settings, change the endpoint to
`https://bootstrap2.pactus.org/jsonrpc`,
`https://bootstrap3.pactus.org/jsonrpc` or
`https://bootstrap4.pactus.org/jsonrpc`. Bootstrap4 is a pruned node:
it does not serve old blocks.

**Practice on testnet instead.** Test coins, no real value. Set the
endpoint to `https://testnet1.pactus.org/jsonrpc` and the network to
`testnet` — the two fields on the extension's settings page — and
cross-check on phoenix.pactusscan.com.

## Install from PyPI (Linux, macOS, Windows)

No clone needed. Install `uv` once (astral.sh/uv), then add this server
block to your client's config file (paths below). `uvx` downloads the
package from [PyPI](https://pypi.org/project/pactus-chain-mcp/) the first
time it runs:

```json
{
  "mcpServers": {
    "pactus-chain": {
      "command": "uvx",
      "args": ["--from", "pactus-chain-mcp==0.1.1", "pactus-chain-mcp-readonly"]
    }
  }
}
```

If the client cannot find `uvx`, put its full path in `command`
(`where uvx` on Windows, `which uvx` on macOS / Linux). The version is
pinned on purpose: change the number to upgrade.

## Config file install (Linux, macOS, Windows)

Install `uv` first (astral.sh/uv), then, in the repo:

```sh
uv sync   # once: creates .venv from the pinned lockfile
```

Add a server block to your client's config file —
`~/Library/Application Support/Claude/claude_desktop_config.json` on
macOS, `%APPDATA%\Claude\claude_desktop_config.json` on Windows. Back the
file up first. If it does not exist, create it with this content. If it
already has other servers, keep them and add `pactus-chain` inside
`mcpServers`.

macOS / Linux:

```json
{
  "mcpServers": {
    "pactus-chain": {
      "command": "PATH_TO_REPO/.venv/bin/python",
      "args": ["-m", "pactus_chain_mcp.readonly"]
    }
  }
}
```

Windows (the venv lives outside the project folder; doubled backslashes
for strict JSON):

```json
{
  "mcpServers": {
    "pactus-chain": {
      "command": "C:\\pactus-venv\\Scripts\\python.exe",
      "args": ["-m", "pactus_chain_mcp.readonly"]
    }
  }
}
```

`command` must be the full path to the python. For testnet practice add
to the block:

```json
"env": {
  "PACTUS_JSONRPC_URL": "https://testnet1.pactus.org/jsonrpc",
  "PACTUS_NETWORK": "testnet"
}
```

Full recipes: [Windows quick start](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/windows.md),
[AI agent commands](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/agents.md)
and [own node](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/own-node.md).

## For AI agents

From a checkout: `uv sync`, then `.venv/bin/python -m
pactus_chain_mcp.readonly`. With no settings the server reads the public
mainnet; the network is named in the session instructions, the startup
line and `get_node_info`. [Copy-paste commands](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/agents.md)
for more clients and a built wheel.

## What you can ask

- The latest block height, hash and time
- An account balance; validators, the committee and stakes
- A committed or pending transaction; whether a signed one is valid
- Node health: peers, sync, configuration
- What an address is: its network, account or validator, key type
- The past transactions of an address, from the
  [PactusScan](https://pactusscan.com) explorer (on by default; the
  address is sent to PactusScan; `PACTUS_ENABLE_ADDRESS_HISTORY=0` turns
  it off)

## Safety

- Reads only by default. The recommended entry registers only reading
  tools and no send tools, so a model on it cannot name a send tool.
- Address history is on by default. It is the one tool that asks a third
  party (PactusScan), and every answer says so. To keep every query on
  your node, set `PACTUS_ENABLE_ADDRESS_HISTORY=0`.
- The server never signs, holds no key and touches no wallet.
- Sending is off unless you turn it on: two environment gates, and
  mainnet needs a spending cap on top.
- Every answer carries its network as a server field, not node text. Node
  free text arrives marked untrusted. Node errors are fixed categories.
  Output is capped at 64 KiB.
- Full security notes and [Known limits](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/security.md).

## Links

- [Known limits and the full trust notes](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/security.md)
- [Windows quick start and platform coverage](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/windows.md)
- [The 25 tools (plus address history) and all settings](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/tools.md)
- [Sending: the flow, the guards, the audit, the test-it-yourself checklist](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/sending-and-mainnet.md)
- [Your own node](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/own-node.md)
- [Development: make commands, hooks, layout](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/develop.md)
- [AI agent recipes](https://github.com/pactus-chain-mcp/Pactus-Chain-MCP/blob/main/docs/agents.md)
- License: MIT — `LICENSE`