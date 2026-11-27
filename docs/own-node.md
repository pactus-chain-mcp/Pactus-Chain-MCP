# Own node (the trusted path)

Prefer your own node, or you need mainnet sending? The node setup below is
the tested path, and it is the only path for mainnet broadcast.

## Node setup

The v1.17.0 generated `config.toml` is dangerous by default (wallet service
on, all interfaces, CORS `*`). The start scripts refuse to launch a node
whose config does not pass a fail-closed check against the hardened
reference in `dev/node/`.

Localnet (private dev chain, JSON-RPC at `127.0.0.1:8545`):

```sh
# one-time init (digest-pinned image; pipe `y` to the seed confirmation)
mkdir -p local/net1
docker run -i -v "$PWD/local/net1":/pactus \
  pactus/pactus@sha256:bb50150a3f2771c80159108d714110bb8fa8e354099b9f27acdc641ce169700f \
  sh -c 'echo y | pactus-daemon init -w=/pactus --localnet -p <PASSWORD> --val-num=4'
printf '%s' '<PASSWORD>' > local/wallet-password-net1.txt
chmod 600 local/wallet-password-net1.txt
# hardened config (the gate validates exactly these bytes)
cp dev/node/config-net1.hardened.toml local/net1/config.toml
# start; refuses on any wrong value, waits for JSON-RPC, then reports ready
dev/node/start_localnet.sh
```

Testnet (real peers, JSON-RPC at `127.0.0.1:18545`):
`dev/node/start_testnet.sh` with the same pattern (`--testnet --val-num=1`,
`config-net2.hardened.toml`, `local/net2`, `wallet-password-net2.txt`).

Running your own node instead? The contract is small: JSON-RPC reachable
at your URL, wallet service off, listeners loopback-only, and the values
from `dev/node/config-net*.hardened.toml`. The server's startup self-check
refuses anything that is not a Pactus JSON-RPC node of the network you
name.

**`PACTUS_JSONRPC_URL` must be a JSON-RPC endpoint — never the node's
public HTTP API (8080) and never gRPC (50051).** On your own node that is
8545; the public testnet RPCs serve it at `/jsonrpc`
(`docs/sending-and-mainnet.md`, Which node). The startup self-check
enforces it: a wrong URL exits before the server serves anything.