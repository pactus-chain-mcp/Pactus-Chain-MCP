"""Stdlib mock Pactus JSON-RPC node for the stdio smoke.

Usage: python dev/mock_node.py [--port 0] [--chain-type 2]
Prints the chosen port on the first stdout line, then serves POST / on 127.0.0.1.
"""

from __future__ import annotations

import argparse
import contextlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class Handler(BaseHTTPRequestHandler):
    chain_type = 2

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        length = int(self.headers.get("Content-Length", 0))
        body: dict[str, Any] = json.loads(self.rfile.read(length) or b"{}")
        response = {"jsonrpc": "2.0", "id": body.get("id"), "result": self._result(body)}
        data = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def _result(body: dict[str, Any]) -> dict[str, Any]:
        method = body.get("method")
        if method == "pactus.blockchain.get_blockchain_info":
            return {
                "last_block_height": 42,
                "last_block_hash": "ab" * 32,
                "last_block_time": 1794230050,
                "total_accounts": 3,
                "total_validators": 2,
                "active_validators": 2,
                "total_power": 2,
                "committee_power": 2,
                "in_committee": True,
                "committee_size": 2,
                "chain_type": Handler.chain_type,
                "sync_progress": 1.0,
            }
        if method == "pactus.network.get_node_info":
            return {
                "network_name": "localnet",
                "moniker": "mock-node",
                "agent": "Pactus/1.17.0",
                "peer_id": "16Uiu2HAmMockPeerId000000000000000000000000000",
                "started_at": 1794228555,
                "current_time": 1794230050,
                "reachability": "public",
                "services": 3,
                "services_names": "FULL | PRUNED",
                "local_addrs": ["127.0.0.1:22201"],
                "protocols": ["/pactus-localnet/stream/v1"],
                "clock_offset": 0,
                "connection_info": {},
                "zmq_publishers": [
                    {"topic": "block_info", "address": "127.0.0.1:28332", "hwm": 1000}
                ],
            }
        return {}

    def log_message(self, format: str, *args: Any) -> None:  # keep output clean
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--chain-type", type=int, default=2)
    args = parser.parse_args()
    Handler.chain_type = args.chain_type
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(server.server_address[1], flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()


if __name__ == "__main__":
    main()
