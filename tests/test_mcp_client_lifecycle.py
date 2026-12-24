import asyncio
from types import SimpleNamespace

import pytest

from mcp_tools import client as mc


class FakeClient:
    def __init__(self, *, listed=None, list_delay=0, call_delay=0, close_delay=0):
        self.listed = listed or []
        self.list_delay = list_delay
        self.call_delay = call_delay
        self.close_delay = close_delay
        self.entered = False
        self.exited = False
        self.calls = []

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self.close_delay:
            await asyncio.sleep(self.close_delay)
        self.exited = True

    async def list_tools(self):
        if self.list_delay:
            await asyncio.sleep(self.list_delay)
        return self.listed

    async def call_tool(self, name, args, raise_on_error=False):
        self.calls.append((name, args))
        if self.call_delay:
            await asyncio.sleep(self.call_delay)
        return "ok"


class ConcurrentFakeClient(FakeClient):
    """记录建连 / 列举并发峰值的假客户端，用于验证并发启动。"""

    shared = None

    def __init__(self, *, listed=None, enter_delay=0.01, list_delay=0.01,
                 fail_enter=False):
        super().__init__(listed=listed, list_delay=list_delay)
        self.enter_delay = enter_delay
        self.fail_enter = fail_enter

    async def __aenter__(self):
        stats = self.shared
        if stats is not None:
            stats["active"] += 1
            stats["peak"] = max(stats["peak"], stats["active"])
        try:
            if self.enter_delay:
                await asyncio.sleep(self.enter_delay)
            if self.fail_enter:
                raise RuntimeError("enter failed")
            self.entered = True
            return self
        finally:
            if stats is not None:
                stats["active"] -= 1

    async def list_tools(self):
        stats = self.shared
        if stats is not None:
            stats.setdefault("list_active", 0)
            stats.setdefault("list_peak", 0)
            stats["list_active"] += 1
            stats["list_peak"] = max(stats["list_peak"], stats["list_active"])
        try:
            return await super().list_tools()
        finally:
            if stats is not None:
                stats["list_active"] -= 1


def tool(name):
    return SimpleNamespace(name=name, description="test", input_schema={
        "type": "object", "properties": {}
    })


@pytest.mark.anyio
async def test_aenter_connects_servers_concurrently(monkeypatch):
    """P2-04：多服务端建连必须重叠，且保持 servers 顺序与失败隔离。"""
    stats = {"active": 0, "peak": 0}
    fakes = {
        "s1": ConcurrentFakeClient(enter_delay=0.02),
        "s2": ConcurrentFakeClient(enter_delay=0.02),
        "s3": ConcurrentFakeClient(enter_delay=0.02, fail_enter=True),
    }
    for f in fakes.values():
        f.shared = stats

    monkeypatch.setattr(mc, "Client", lambda transport: _fake_for(transport, fakes))
    hub = mc.McpHub({"s1": "a.py", "s2": "b.py", "s3": "c.py"})

    await hub.__aenter__()
    try:
        assert stats["peak"] >= 2, f"服务端未并发建连（peak={stats['peak']}）"
        assert hub.connected_servers == ["s1", "s2"]
        assert hub.failed_servers == ["s3"]
        assert fakes["s1"].entered and fakes["s2"].entered
        assert not fakes["s3"].entered
    finally:
        await hub.__aexit__(None, None, None)
    assert fakes["s1"].exited and fakes["s2"].exited


def _fake_for(transport, fakes):
    # StdioTransport 的 args 为服务端脚本路径，用脚本名定位对应假客户端
    script = transport.args[0]
    return fakes[{"a.py": "s1", "b.py": "s2", "c.py": "s3"}[script]]


@pytest.mark.anyio
async def test_list_tools_is_concurrent(monkeypatch):
    """P2-04：工具列表获取同样并发，且按服务端顺序装配。"""
    stats = {"active": 0, "peak": 0, "list_active": 0, "list_peak": 0}
    fakes = {
        "s1": ConcurrentFakeClient(listed=[tool("t1")], enter_delay=0,
                                   list_delay=0.02),
        "s2": ConcurrentFakeClient(listed=[tool("t2")], enter_delay=0,
                                   list_delay=0.02),
    }
    for f in fakes.values():
        f.shared = stats
    monkeypatch.setattr(mc, "Client", lambda transport: _fake_for(transport, fakes))
    hub = mc.McpHub({"s1": "a.py", "s2": "b.py"})

    await hub.__aenter__()
    try:
        assert stats["list_peak"] >= 2, f"工具列举未并发（peak={stats['list_peak']}）"
        assert [t["name"] for t in hub.tools] == ["t1", "t2"]
    finally:
        await hub.__aexit__(None, None, None)


@pytest.mark.anyio
async def test_call_timeout_returns_explicit_error(monkeypatch):
    fake = FakeClient(call_delay=0.05)
    hub = mc.McpHub({})
    hub._clients["test"] = fake
    hub._tool_server["ping"] = "test"
    hub._tools = [{"name": "ping", "server": "test", "description": "",
                   "input_schema": {"type": "object", "properties": {}}}]
    monkeypatch.setattr(mc, "TOOL_CALL_TIMEOUT", 0.001)

    result = await hub.call_tool("ping")

    assert "超时" in result


@pytest.mark.anyio
async def test_list_timeout_marks_server_failed(monkeypatch):
    fake = FakeClient(listed=[tool("ping")], list_delay=0.05)
    monkeypatch.setattr(mc, "Client", lambda transport: fake)
    monkeypatch.setattr(mc, "TOOL_LIST_TIMEOUT", 0.001)
    hub = mc.McpHub({"test": "ignored.py"})

    await hub.__aenter__()

    assert "test" in hub.failed_servers
    assert hub.tools == []
    await hub.__aexit__(None, None, None)
    assert fake.exited is True


@pytest.mark.anyio
async def test_exit_clears_routes_and_tools(monkeypatch):
    fake = FakeClient(listed=[tool("ping")])
    monkeypatch.setattr(mc, "Client", lambda transport: fake)
    hub = mc.McpHub({"test": "ignored.py"})

    await hub.__aenter__()
    assert hub.tools
    await hub.__aexit__(None, None, None)

    assert fake.exited is True
    assert hub.tools == []
    assert hub.connected_servers == []
    assert hub._tool_server == {}
    assert hub.failed_servers == []


@pytest.mark.anyio
async def test_refresh_removes_old_routes(monkeypatch):
    fake = FakeClient(listed=[tool("old")])
    monkeypatch.setattr(mc, "Client", lambda transport: fake)
    hub = mc.McpHub({"test": "ignored.py"})

    await hub.__aenter__()
    fake.listed = [tool("new")]
    await hub.refresh_tools()

    assert [item["name"] for item in hub.tools] == ["new"]
    assert hub._tool_server == {"new": "test"}
    await hub.__aexit__(None, None, None)
