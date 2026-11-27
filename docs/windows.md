# Windows

How to start the server on Windows, and what is verified there. The trust
note in the README (full form: `docs/security.md`) applies to every
preset on this page: these are third-party nodes — cross-check what
matters on the explorer (testnet: phoenix.pactusscan.com,
mainnet: pactusscan.com).

## Claude Desktop with the .mcpb (verified)

The one-file install. Verified on Windows 11 with Claude Desktop (the
free plan works): the bundle installs from Settings → Desktop app →
Extensions, shows as Running, and a live mainnet chat answered a chain
question with the reading tools — the answer named the network.

1. Get the `.mcpb` file: it is provided with the release.
2. Claude Desktop: Settings → Desktop app → Extensions → install the
   `.mcpb` file.
3. Keep the default endpoint: with zero config the server reads the public
   MAINNET (`https://bootstrap1.pactus.org/jsonrpc`) — reads only.
4. `pactus-chain` shows as Running. Ask for the current block height and
   compare it with pactusscan.com.

**If it shows as stopped.** The default host may be down: change the
endpoint in the extension's settings to
`https://bootstrap2.pactus.org/jsonrpc`,
`https://bootstrap3.pactus.org/jsonrpc` or
`https://bootstrap4.pactus.org/jsonrpc`. Bootstrap4 is a pruned node:
it does not serve old blocks.

The endpoint and the network label are the two fields on the extension's
settings page (default: the public mainnet). For testnet practice:
`https://testnet1.pactus.org/jsonrpc` + `testnet` (test coins, no real
value; cross-check on phoenix.pactusscan.com). No broadcast env vars in
this install: the bundle exposes the read-only entry point.

## Claude Desktop with the config file (verified)

The manual route, verified on Windows 11: the server starts, Claude
Desktop shows it as Running, and the chain height and the active-validator
count matched the explorer.

1. **Install uv** (PowerShell; the official one-liner from astral.sh/uv):
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```
2. **Open a terminal in the project folder** (PowerShell, `cd` into it).
3. **Build the environment OUTSIDE the project** so it never touches a
   Linux `.venv` in the same folder:
   ```powershell
   $env:UV_PROJECT_ENVIRONMENT = "C:\pactus-venv"
   uv sync
   ```
4. **Check the install** (it prints `ok`):
   ```powershell
   C:\pactus-venv\Scripts\python.exe -c "import pactus_chain_mcp.server; print('ok')"
   ```
5. **Claude Desktop:** Settings → Desktop app → Extensions → Edit config —
   or open `%APPDATA%\Claude\claude_desktop_config.json`. **Back the file
   up first, and quit Claude Desktop from the system tray before
   editing.** Add this as a top-level key (keep a comma after the block if
   the file has other top-level keys; if an `mcpServers` key already
   exists, add `pactus-chain` inside it):
   ```json
   "mcpServers": {
     "pactus-chain": {
       "command": "C:\\pactus-venv\\Scripts\\python.exe",
       "args": ["-m", "pactus_chain_mcp"],
       "env": {
         "PACTUS_JSONRPC_URL": "https://testnet1.pactus.org/jsonrpc",
         "PACTUS_NETWORK": "testnet"
       }
     }
   }
   ```
   The `command` is the FULL path to `python.exe` with DOUBLED backslashes
   (strict JSON), and the env block is the testnet practice preset (test
   coins, no real value) — for the mainnet default omit the `env` block
   (zero config reads the public mainnet). No `PACTUS_ENABLE_BROADCAST`
   line.
6. **Restart Claude Desktop.** Settings → Desktop app → Extensions shows
   `pactus-chain` as Running. Ask for the current chain height and compare
   it with phoenix.pactusscan.com.
7. **Troubleshooting.** Logs: the View logs button in Extensions, and the
   `%APPDATA%\Claude\logs` folder. The two first errors: "No module named
   fcntl" — an old checkout: the current code imports the lock lazily (step
   4 prints `ok`), so re-sync and restart. JSON errors (missing comma,
   single backslashes) — the config is strict JSON: every top-level key
   ends with a comma except the last, and Windows paths use doubled
   backslashes (`C:\\pactus-venv\\...`).

## The read-only entry in Claude Desktop

The read-only entry point (zero config) uses the same steps with
`"args": ["-m", "pactus_chain_mcp.readonly"]` and no `env` block — the
zero-config default applies (the public mainnet, reads only). Verified
through the `.mcpb` install above.

Still untested on Windows: pointing the extension at another host through
its settings page, Cursor, and the own-node setup (Docker + the repo's
shell scripts). The full line:
`docs/security.md` (Known limits, Platform coverage).

## The unit layer on Windows

The unit layer runs on Windows with `uv sync` then
`uv run pytest -q tests/unit`.