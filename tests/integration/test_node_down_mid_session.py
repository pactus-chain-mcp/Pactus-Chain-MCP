"""Node dies mid-session (the integration half of the
unit-layer fail-closed proof): the server started against a live node; the
node is destroyed; the next tool call answers "unreachable" as a bounded
ToolError — no hang, no crash. A dedicated throwaway node keeps this test
independent of the session node.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Iterator

import pytest
from conftest import _free_port_block, _OwnedNode, _spawn_session

pytestmark = pytest.mark.integration

CACHE_TTL_S = 5.0


@pytest.fixture()
def dying_node() -> Iterator[_OwnedNode]:
    if shutil.which("docker") is None:
        pytest.skip("node-down test needs Docker (dedicated throwaway node)")
    node = _OwnedNode("dn", val_num=4, auth=None, port_block=_free_port_block(7, set()))
    node.start()
    yield node
    node.close()


def test_tools_unreachable_after_node_down(dying_node: _OwnedNode) -> None:
    session = _spawn_session(dying_node.url, "localnet", None, None)
    try:
        # Serves while the node is up.
        session.call("get_chain_info")
        # Kills the node (ports freed immediately).
        dying_node.destroy()
        # Uncached tool first: refuses with the bounded operator message.
        err = session.call_error("get_mempool", {})
        assert "unreachable" in err, err
        # Cached tool: the 5 s TTL must not serve a stale answer — after the
        # expiry the same failure comes from the cache path too.
        time.sleep(CACHE_TTL_S + 1.0)
        err = session.call_error("get_chain_info", {})
        assert "unreachable" in err, err
    finally:
        session.close()
