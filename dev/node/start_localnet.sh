#!/bin/sh

# Start the localnet node; refuses to start unless the hardened
# config passes the fail-closed gate. JSON-RPC at 127.0.0.1:8545, netns-shared.
# Password re-piped into the pactus-wpass-net1 volume each run (stale share).
set -e
cd "$(dirname "$0")/../.."

DIGEST="pactus/pactus@sha256:bb50150a3f2771c80159108d714110bb8fa8e354099b9f27acdc641ce169700f"
WORK=local/net1
PWFILE=local/wallet-password-net1.txt
WVOL=pactus-wpass-net1

echo "--- wallet password volume ---"
[ -f "$PWFILE" ] || { echo "missing $PWFILE: refusing to start"; exit 1; }
docker run --rm -i -v "$WVOL":/wpass "$DIGEST" \
    sh -c 'umask 077; cat > /wpass/.wpass && echo password volume ready' < "$PWFILE"

echo "--- config check (fail closed) ---"
# The gate prints the sha256 of the exact bytes it validated; the node
# container re-verifies that hash before the daemon starts (TOCTOU guard).
# Capture to a file (command substitution would strip the trailing newline).
RAW_FILE=$(mktemp)
trap 'rm -f "$RAW_FILE"' EXIT
i=0
until [ -s "$RAW_FILE" ] || [ "$i" -ge 5 ]; do
    docker run --rm -v "$PWD/$WORK":/pactus:ro "$DIGEST" cat /pactus/config.toml > "$RAW_FILE"
    i=$((i + 1))
done
[ -s "$RAW_FILE" ] || { echo "config read failed (empty after 5 tries): refusing to start"; exit 1; }
CHECK_OUT=$(python3 dev/node/config_check.py < "$RAW_FILE")
echo "$CHECK_OUT"
CONFIG_HASH=$(printf '%s\n' "$CHECK_OUT" | sed -n 's/^CONFIG_SHA256=//p')
printf '%s' "$CONFIG_HASH" | grep -Exq '[0-9a-f]{64}' \
    || { echo "config hash malformed: refusing to start"; exit 1; }

echo "--- starting pactus-localnet ---"
# config.toml is not file-bound :ro (stale host view would make
# docker mount an empty file); the sha256 check below still gates the
# daemon on the exact hardened bytes.
docker rm -f pactus-localnet >/dev/null 2>&1 || true
docker run -d --name pactus-localnet \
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
    "http://127.0.0.1:8545", data=body, headers={"Content-Type": "application/json"}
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
        docker logs --tail 20 pactus-localnet
        exit 1
    fi
    sleep 1
done

echo "node ready; JSON-RPC at http://127.0.0.1:8545"
