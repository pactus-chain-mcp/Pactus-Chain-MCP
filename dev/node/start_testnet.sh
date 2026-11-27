#!/bin/sh

# Start the testnet node; refuses to start unless the hardened
# config passes the fail-closed gate. JSON-RPC at 127.0.0.1:18545, netns-shared.
# Password re-piped into the pactus-wpass-net2 volume each run (stale share).
set -e
cd "$(dirname "$0")/../.."

DIGEST="pactus/pactus@sha256:bb50150a3f2771c80159108d714110bb8fa8e354099b9f27acdc641ce169700f"
WORK=local/net2
PWFILE=local/wallet-password-net2.txt
WVOL=pactus-wpass-net2

echo "--- wallet password volume ---"
[ -f "$PWFILE" ] || { echo "missing $PWFILE: refusing to start"; exit 1; }
docker run --rm -i -v "$WVOL":/wpass "$DIGEST" \
    sh -c 'umask 077; cat > /wpass/.wpass && echo password volume ready' < "$PWFILE"

echo "--- config check (fail closed) ---"
# Capture to a file (command substitution would strip the trailing newline).
RAW_FILE=$(mktemp)
trap 'rm -f "$RAW_FILE"' EXIT
i=0
until [ -s "$RAW_FILE" ] || [ "$i" -ge 5 ]; do
    docker run --rm -v "$PWD/$WORK":/pactus:ro "$DIGEST" cat /pactus/config.toml > "$RAW_FILE"
    i=$((i + 1))
done
[ -s "$RAW_FILE" ] || { echo "config read failed (empty after 5 tries): refusing to start"; exit 1; }
CHECK_OUT=$(python3 dev/node/config_check.py < "$RAW_FILE" \
    --jsonrpc-port 18545 --grpc-port 15051 --allow-relay)
echo "$CHECK_OUT"
CONFIG_HASH=$(printf '%s\n' "$CHECK_OUT" | sed -n 's/^CONFIG_SHA256=//p')
printf '%s' "$CONFIG_HASH" | grep -Exq '[0-9a-f]{64}' \
    || { echo "config hash malformed: refusing to start"; exit 1; }

echo "--- starting pactus-testnet ---"
docker rm -f pactus-testnet >/dev/null 2>&1 || true
docker run -d --name pactus-testnet \
    --restart unless-stopped \
    --network container:"$(hostname)" \
    -v "$PWD/$WORK":/pactus \
    -v "$WVOL":/wpass:ro \
    "$DIGEST" \
    sh -c "echo '$CONFIG_HASH  /pactus/config.toml' | sha256sum -c - && pactus-daemon start -w=/pactus --password-from-file=/wpass/.wpass"

echo "--- waiting for JSON-RPC (up to 60 s) ---"
tries=0
until python3 - 2>/dev/null <<'EOF'
import json, urllib.request

body = json.dumps(
    {"jsonrpc": "2.0", "id": 1, "method": "pactus.blockchain.get_blockchain_info", "params": {}}
).encode()
req = urllib.request.Request(
    "http://127.0.0.1:18545", data=body, headers={"Content-Type": "application/json"}
)
with urllib.request.urlopen(req, timeout=3) as r:
    data = json.load(r)
result = data.get("result")
assert isinstance(result, dict) and isinstance(result.get("last_block_height"), int)
EOF
do
    tries=$((tries + 1))
    if [ "$tries" -ge 60 ]; then
        echo "node did not answer in 60 s; last logs:"
        docker logs --tail 20 pactus-testnet
        exit 1
    fi
    sleep 1
done

echo "node ready; JSON-RPC at http://127.0.0.1:18545"
