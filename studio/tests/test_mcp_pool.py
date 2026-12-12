"""The indexer keeps one server process between calls and recovers from a dead one."""

import pytest

from m2lab import mcp_bridge
from m2lab.settings import load_settings


@pytest.mark.skipif(not mcp_bridge.available("indexer"), reason="indexer server not present")
def test_pool_reuses_and_recovers():
    s = load_settings()
    pool = mcp_bridge._pool
    mcp_bridge.pooled_call("indexer", "list_sessions", {}, s)
    keys = [k for k in pool._sessions if k.startswith("indexer\0")]
    assert len(keys) == 1
    first = pool._sessions[keys[0]][1]
    mcp_bridge.pooled_call("indexer", "list_sessions", {}, s)
    assert pool._sessions[keys[0]][1] is first  # same session, no new process

    # a broken session is replaced and the call still succeeds
    class Dead:
        async def call_tool(self, *a, **k):
            raise ConnectionError("gone")

    stack, _, lock = pool._sessions[keys[0]]
    pool._sessions[keys[0]] = (stack, Dead(), lock)
    out = mcp_bridge.pooled_call("indexer", "list_sessions", {}, s)
    assert isinstance(out, str)
    assert not isinstance(pool._sessions[keys[0]][1], Dead)


@pytest.mark.skipif(not mcp_bridge.available("indexer"), reason="indexer server not present")
def test_pool_keeps_one_process_per_server(tmp_path, monkeypatch):
    s1 = load_settings()
    mcp_bridge.pooled_call("indexer", "list_sessions", {}, s1)
    monkeypatch.setenv("INDEXER_DB", str(tmp_path / "other.db"))
    s2 = load_settings()
    mcp_bridge.pooled_call("indexer", "list_sessions", {}, s2)
    assert len([k for k in mcp_bridge._pool._sessions if k.startswith("indexer\0")]) == 1
