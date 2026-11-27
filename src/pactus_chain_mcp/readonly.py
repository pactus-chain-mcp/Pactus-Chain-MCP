"""The read-only entry point: the reading tools only, zero env.

The five unsigned-tx builders and broadcast_transaction are not registered
here, so a model on this entry cannot name a send tool. The full entry
(pactus_chain_mcp.server.main) stays available and keeps its env gates;
the server never signs.
"""

from __future__ import annotations

import os

from pactus_chain_mcp.config import PUBLISHED_DEFAULTS, Config, load_config
from pactus_chain_mcp.server import _run


def _published_config() -> Config:
    # Zero env: the published mainnet default (surfaced at startup and in
    # get_node_info); any PACTUS_* env value wins over it.
    return load_config(os.environ, defaults=PUBLISHED_DEFAULTS)


def main() -> None:
    _run(_published_config, include_tx_family=False)


if __name__ == "__main__":
    main()
