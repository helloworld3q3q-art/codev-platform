from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.types import TextContent

from codev_platform.codegraph import server as cg_server
from codev_platform.core.repos import RepoSpec


class _FakeBackend:
    def __init__(
        self,
        text: str | None = None,
        *,
        boom: bool = False,
        is_error: bool = False,
        repo: Path | None = None,
    ) -> None:
        self.text = text or ""
        self.boom = boom
        self.is_error = is_error
        self.alive = True
        self.ready = True
        self.warmed = True
        self.cold_request_active = False
        self.repo = repo
        self.calls: list[dict | None] = []
        self.list_calls = 0

    async def request(self, kind: str, name: str | None = None, args: dict | None = None):
        if self.boom:
            raise RuntimeError(self.text or "boom")
        if kind == "list":
            self.list_calls += 1
            return SimpleNamespace(tools=[])
        if name == "codegraph_status":
            self.warmed = True
        self.calls.append(args)
        return SimpleNamespace(
            content=[TextContent(type="text", text=self.text)],
            isError=self.is_error,
        )


def test_后端环境强制关闭watcher与共享daemon(monkeypatch):
    """常态 MCP 后端不得继承外部环境中的 watcher 或 daemon 开关。"""
    monkeypatch.setenv("CODEGRAPH_NO_WATCH", "0")
    monkeypatch.setenv("CODEGRAPH_NO_DAEMON", "0")

    environment = cg_server._codegraph_backend_environment()

    assert environment["CODEGRAPH_NO_WATCH"] == "1"
    assert environment["CODEGRAPH_NO_DAEMON"] == "1"


def test_后端启动参数显式关闭watcher():
    """进程命令行必须显式关闭常态 watcher。"""
    assert cg_server._codegraph_backend_arguments() == ["serve", "--mcp", "--no-watch"]


def test_已构造后端在启动时读取server最新命令(monkeypatch, tmp_path):
    """兼容门面替换命令后，已缓存的后端也必须沿用旧动态读取语义。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    observed: list[str] = []
    backend = cg_server._Backend("demo", repo)

    @asynccontextmanager
    async def stdio(parameters):
        observed.append(parameters.command)
        yield object(), object()

    class Session:
        def __init__(self, _read, _write) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def initialize(self) -> None:
            return None

    async def writer_absent() -> None:
        return None

    async def serve(_session) -> None:
        return None

    monkeypatch.setattr(cg_server, "_CODEGRAPH_CMD", "replacement-codegraph")
    monkeypatch.setattr(cg_server, "stdio_client", stdio)
    monkeypatch.setattr(cg_server, "ClientSession", Session)
    monkeypatch.setattr(backend, "_require_backend_spawn_permitted", lambda: None)
    monkeypatch.setattr(backend, "_require_writer_absent", writer_absent)
    monkeypatch.setattr(backend, "_serve_requests", serve)

    asyncio.run(backend._run_stdio_session())

    assert observed == ["replacement-codegraph"]


def test_已构造后端动态转发server日志门面(monkeypatch, tmp_path):
    """后端不得捕获构造期 logger，便于运行期统一替换日志出口。"""
    monkeypatch.setattr(cg_server, "_flog", lambda _message: None)
    backend = cg_server._Backend("demo", tmp_path)
    observed: list[str] = []
    monkeypatch.setattr(cg_server, "_flog", observed.append)

    async def run() -> None:
        async def fail() -> None:
            raise RuntimeError("detached failed")

        task = asyncio.create_task(fail())
        await asyncio.wait({task})
        backend._consume_detached_child(task)

    asyncio.run(run())

    assert len(observed) == 1
    assert "detached failed" in observed[0]


def test_后端整个stdio会话持续持有共享操作租约(monkeypatch, tmp_path):
    """MCP 的追赶同步窗口必须与 reindex `codegraph sync` 串行化。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    events: list[str] = []
    held = {"value": False}

    @contextmanager
    def lease(path):
        assert path == repo
        held["value"] = True
        events.append("enter")
        try:
            yield
        finally:
            held["value"] = False
            events.append("exit")

    @asynccontextmanager
    async def stdio(_parameters):
        assert held["value"] is True
        yield object(), object()

    class Session:
        def __init__(self, _read, _write) -> None:
            pass

        async def __aenter__(self):
            assert held["value"] is True
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def initialize(self) -> None:
            assert held["value"] is True

    monkeypatch.setattr(cg_server, "codegraph_operation_lease", lease)
    monkeypatch.setattr(cg_server, "stdio_client", stdio)
    monkeypatch.setattr(cg_server, "ClientSession", Session)
    monkeypatch.setattr(cg_server, "_flog", lambda _message: None)
    backend = cg_server._Backend("demo", repo)

    async def run() -> None:
        task = asyncio.create_task(backend._run())
        await asyncio.wait_for(backend._startup.ready.wait(), timeout=1.0)
        assert held["value"] is True
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(run())

    assert events == ["enter", "exit"]


def test_后端在创建stdio前二次复核维护marker(monkeypatch, tmp_path):
    """初次准入后 marker 新启用时，不得再创建会被维护方收敛的子进程。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    repo = tmp_path / "repo"
    repo.mkdir()
    stdio_created = False

    @asynccontextmanager
    async def stdio(_parameters):
        nonlocal stdio_created
        stdio_created = True
        yield object(), object()

    monkeypatch.setattr(codegraph_gate, "codegraph_backend_start_permitted", lambda: False)
    monkeypatch.setattr(cg_server, "stdio_client", stdio)
    monkeypatch.setattr(cg_server, "_flog", lambda _message: None)
    backend = cg_server._Backend("demo", repo)

    asyncio.run(backend._run())

    assert stdio_created is False
    assert isinstance(backend._startup.error, codegraph_gate.CodegraphMaintenanceGateError)


def test_后端冷启动强校验在工作线程执行(monkeypatch, tmp_path):
    """systemd/cgroup 强校验可能阻塞，不能占住 MCP 事件循环。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    repo = tmp_path / "repo"
    repo.mkdir()
    caller_thread = threading.get_ident()
    check_threads: list[int] = []
    release = asyncio.Event()

    def 强校验() -> None:
        check_threads.append(threading.get_ident())

    async def 就绪后等待(self) -> None:
        self._startup.mark_ready()
        await release.wait()

    monkeypatch.setattr(codegraph_gate, "require_codegraph_service_start_permitted", 强校验)
    monkeypatch.setattr(codegraph_gate, "codegraph_backend_start_permitted", lambda: True)
    monkeypatch.setattr(cg_server._Backend, "_run", 就绪后等待)
    backend = cg_server._Backend("demo", repo)

    async def 运行() -> None:
        await backend.ensure()
        release.set()
        assert backend._startup.task is not None
        await asyncio.wait_for(backend._startup.task, timeout=0.1)

    asyncio.run(运行())

    assert check_threads and check_threads[0] != caller_thread


def test_HTTP启动先复核维护门禁(monkeypatch):
    """HTTP 监听之前必须拒绝维护期或锁状态不可证明的启动。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    def _拒绝启动() -> None:
        raise codegraph_gate.CodegraphMaintenanceGateError("维护门禁拒绝 CodeGraph 启动")

    monkeypatch.setattr(codegraph_gate, "require_codegraph_service_start_permitted", _拒绝启动)

    with pytest.raises(codegraph_gate.CodegraphMaintenanceGateError):
        asyncio.run(cg_server.run_http(port=0))


def test_HTTP启动在runtime_mask保持时拒绝(monkeypatch):
    """restore 后未显式恢复 CodeGraph 时，直接 HTTP 启动也不能绕过 hold。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    monkeypatch.setattr(codegraph_gate, "_runtime_mask_active", lambda: True)

    with pytest.raises(codegraph_gate.CodegraphMaintenanceGateError):
        asyncio.run(cg_server.run_http(port=0))


def test_后端ensure维护门禁拒绝时不创建任务(monkeypatch, tmp_path):
    """每次懒后端启动前都要复核，拒绝时不能触发 CodeGraph spawn。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    monkeypatch.setattr(codegraph_gate, "codegraph_backend_start_permitted", lambda: False)
    monkeypatch.setattr(
        codegraph_gate,
        "require_codegraph_service_start_permitted",
        lambda: pytest.fail("marker 已启用时不得再执行受管服务强校验"),
    )
    backend = cg_server._Backend("demo", tmp_path)

    with pytest.raises(codegraph_gate.CodegraphMaintenanceGateError):
        asyncio.run(backend.ensure())

    assert backend._startup.task is None


def test_后端ensure受管服务身份拒绝时不创建任务(monkeypatch, tmp_path):
    """手工 Python 代理即使维护许可通过，也不得启动 CodeGraph 子进程。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    def _拒绝服务身份() -> None:
        raise codegraph_gate.CodegraphMaintenanceGateError("当前进程不属于固定 CodeGraph unit")

    monkeypatch.setattr(
        codegraph_gate,
        "require_codegraph_service_start_permitted",
        _拒绝服务身份,
    )
    monkeypatch.setattr(
        codegraph_gate,
        "codegraph_backend_start_permitted",
        lambda: True,
    )
    backend = cg_server._Backend("demo", tmp_path)

    with pytest.raises(codegraph_gate.CodegraphMaintenanceGateError):
        asyncio.run(backend.ensure())

    assert backend._startup.task is None


def test_已启动代理在runtime_mask后ensure仍拒绝请求(monkeypatch, tmp_path):
    """已有 detached 代理不得因后端已存在而继续触发 catch-up。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    monkeypatch.setattr(codegraph_gate, "_runtime_mask_active", lambda: True)
    backend = cg_server._Backend("demo", tmp_path)

    with pytest.raises(codegraph_gate.CodegraphMaintenanceGateError):
        asyncio.run(backend.ensure())

    assert backend._startup.task is None


def test_list_tools仍复核维护门禁(monkeypatch):
    """静态工具契约不能成为绕过维护门禁的旁路。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    def _拒绝请求() -> None:
        raise codegraph_gate.CodegraphMaintenanceGateError("维护门禁拒绝 CodeGraph 请求")

    monkeypatch.setattr(codegraph_gate, "require_codegraph_request_permitted", _拒绝请求)

    assert asyncio.run(cg_server.list_tools()) == []


def test_冷启动中的后端查询快速返回暂态错误(monkeypatch, tmp_path):
    backend = _FakeBackend(repo=tmp_path)
    backend.warmed = False
    backend.cold_request_active = True
    monkeypatch.setattr(cg_server._maintenance_gate, "require_codegraph_request_permitted", lambda: None)
    monkeypatch.setattr(cg_server, "_active_pid", lambda: "demo")
    monkeypatch.setattr(cg_server, "_backend_slots_for", lambda _pid: [("main", backend)])
    monkeypatch.setattr(cg_server, "route_repo_request", lambda slots, _name, args: (slots, args))
    monkeypatch.setattr(cg_server, "_log_usage", lambda _entry: None)

    async def run() -> None:
        content = await cg_server.call_tool("codegraph_explore", {"query": "sea rail"})
        assert json.loads(content[0].text)["code"] == "upstream_unavailable"
        assert backend.calls == []

    asyncio.run(run())


def test_后端启动中查询快速返回暂态错误(monkeypatch, tmp_path):
    backend = _FakeBackend(repo=tmp_path)
    backend.warmed = False
    backend.ready = False
    monkeypatch.setattr(cg_server._maintenance_gate, "require_codegraph_request_permitted", lambda: None)
    monkeypatch.setattr(cg_server, "_active_pid", lambda: "demo")
    monkeypatch.setattr(cg_server, "_backend_slots_for", lambda _pid: [("main", backend)])
    monkeypatch.setattr(cg_server, "route_repo_request", lambda slots, _name, args: (slots, args))
    monkeypatch.setattr(cg_server, "_log_usage", lambda _entry: None)

    content = asyncio.run(cg_server.call_tool("codegraph_explore", {"query": "sea rail"}))

    assert json.loads(content[0].text)["code"] == "upstream_unavailable"
    assert backend.calls == []


def test_并发冷请求只允许一个进入原生会话(monkeypatch, tmp_path):
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowColdBackend(_FakeBackend):
        def __init__(self) -> None:
            super().__init__(repo=tmp_path)
            self.alive = False
            self.warmed = False

        async def request(self, _kind, _name=None, args=None):
            self.alive = True
            started.set()
            await release.wait()
            self.warmed = True
            self.calls.append(args)
            return SimpleNamespace(content=[TextContent(type="text", text="ready")], isError=False)

    backend = _SlowColdBackend()
    monkeypatch.setattr(cg_server._maintenance_gate, "require_codegraph_request_permitted", lambda: None)
    monkeypatch.setattr(cg_server, "_COLD_REQUEST_ADMISSIONS", {})
    monkeypatch.setattr(cg_server, "_active_pid", lambda: "demo")
    monkeypatch.setattr(cg_server, "_backend_slots_for", lambda _pid: [("main", backend)])
    monkeypatch.setattr(cg_server, "route_repo_request", lambda slots, _name, args: (slots, args))
    monkeypatch.setattr(cg_server, "_log_usage", lambda _entry: None)

    async def run() -> None:
        first = asyncio.create_task(cg_server.call_tool("codegraph_explore", {"query": "first"}))
        await asyncio.wait_for(started.wait(), timeout=0.2)
        second = await cg_server.call_tool("codegraph_explore", {"query": "second"})
        assert json.loads(second[0].text)["code"] == "upstream_unavailable"
        release.set()
        assert [item.text for item in await first] == ["ready"]

    asyncio.run(run())
    assert backend.calls == [{"query": "first"}]


def test_已启动代理在runtime_mask后拒绝list与call(monkeypatch):
    """静态目录和工具调用都必须再次确认 hold，不能访问旧后端。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    monkeypatch.setattr(
        codegraph_gate,
        "require_codegraph_request_permitted",
        lambda: (_ for _ in ()).throw(codegraph_gate.CodegraphMaintenanceGateError("维护门禁")),
    )
    monkeypatch.setattr(
        cg_server,
        "_backend_slots_for",
        lambda _pid: pytest.fail("runtime hold 生效后不得访问后端"),
    )
    monkeypatch.setattr(cg_server, "_log_usage", lambda _record: None)

    listed = asyncio.run(cg_server.list_tools())
    result = asyncio.run(cg_server.call_tool("codegraph_search", {"query": "Target"}))

    assert listed == []
    assert len(result) == 1
    assert "维护门禁" in result[0].text


def test_call_tool维护门禁拒绝时不访问后端(monkeypatch):
    """调用工具必须先过门禁，不能直接触发后端 ensure 或懒启动。"""
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    def _拒绝请求() -> None:
        raise codegraph_gate.CodegraphMaintenanceGateError("维护门禁拒绝 CodeGraph 请求")

    monkeypatch.setattr(codegraph_gate, "require_codegraph_request_permitted", _拒绝请求)
    monkeypatch.setattr(
        cg_server,
        "_backend_slots_for",
        lambda _pid: pytest.fail("维护门禁拒绝后不得访问后端"),
    )
    monkeypatch.setattr(cg_server, "_log_usage", lambda _record: None)

    result = asyncio.run(cg_server.call_tool("codegraph_search", {"query": "Target"}))

    assert len(result) == 1
    assert "维护门禁" in result[0].text


def _run_call(monkeypatch, slots, args=None, *, name="codegraph_search"):
    monkeypatch.setattr(cg_server, "_backend_slots_for", lambda pid: slots)
    monkeypatch.setattr(cg_server, "_log_usage", lambda record: None)
    monkeypatch.setattr(cg_server, "_COLD_REQUEST_ADMISSIONS", {})
    token = cg_server._current_project_id.set("demo")
    try:
        return asyncio.run(cg_server.call_tool(name, args or {"query": "Target"}))
    finally:
        cg_server._current_project_id.reset(token)


def _seed_repo_index(repo: Path, names: list[str], *, with_fts: bool = True) -> None:
    db = repo / ".codegraph" / "codegraph.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE nodes ("
        "id TEXT, kind TEXT, name TEXT, qualified_name TEXT, "
        "file_path TEXT, start_line INTEGER)"
    )
    conn.executemany(
        "INSERT INTO nodes VALUES (?, 'class', ?, ?, ?, 1)",
        [
            (f"node-{index}", name, name, f"src/{name}.java")
            for index, name in enumerate(names)
        ],
    )
    if with_fts:
        conn.execute(
            "CREATE VIRTUAL TABLE nodes_fts USING fts5("
            "id, name, qualified_name, content='nodes', content_rowid='rowid')"
        )
        conn.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild')")
    conn.commit()
    conn.close()


def test_call_tool_single_backend_preserves_raw_content(monkeypatch):
    content = _run_call(monkeypatch, [("main", _FakeBackend("main-result"))])

    assert [c.text for c in content] == ["main-result"]


def test_call_tool_routes_distinctive_context_symbol_to_matching_repo(monkeypatch, tmp_path):
    main_path = tmp_path / "main"
    order_path = tmp_path / "orders"
    _seed_repo_index(main_path, ["BootstrapConfiguration"])
    _seed_repo_index(order_path, ["AirOrderController"])
    main = _FakeBackend("main-result", repo=main_path)
    orders = _FakeBackend("orders-result", repo=order_path)

    content = _run_call(
        monkeypatch,
        [("main", main), ("orders", orders)],
        {"task": "分析 AirOrderController 的调用链"},
        name="codegraph_context",
    )

    assert [item.text for item in content] == ["orders-result"]
    assert main.calls == []
    assert orders.calls == [{"task": "分析 AirOrderController 的调用链"}]


def test_call_tool_keeps_all_matching_repos_for_same_symbol(monkeypatch, tmp_path):
    first_path = tmp_path / "first"
    second_path = tmp_path / "second"
    _seed_repo_index(first_path, ["SharedService"])
    _seed_repo_index(second_path, ["SharedService"])
    first = _FakeBackend("first-result", repo=first_path)
    second = _FakeBackend("second-result", repo=second_path)

    content = _run_call(
        monkeypatch,
        [("first", first), ("second", second)],
        {"symbol": "SharedService"},
        name="codegraph_callers",
    )

    assert [item.text for item in content][1::2] == ["first-result", "second-result"]
    assert first.calls == [{"symbol": "SharedService"}]
    assert second.calls == [{"symbol": "SharedService"}]


def test_call_tool_keeps_each_repo_with_distinct_cross_repo_evidence(monkeypatch, tmp_path):
    frontend_path = tmp_path / "frontend"
    backend_path = tmp_path / "backend"
    unrelated_path = tmp_path / "unrelated"
    _seed_repo_index(frontend_path, ["FrontendPage"])
    _seed_repo_index(backend_path, ["BackendService"])
    _seed_repo_index(unrelated_path, ["BootstrapConfiguration"])
    frontend = _FakeBackend("frontend-result", repo=frontend_path)
    backend = _FakeBackend("backend-result", repo=backend_path)
    unrelated = _FakeBackend("unrelated-result", repo=unrelated_path)

    content = _run_call(
        monkeypatch,
        [("frontend", frontend), ("backend", backend), ("unrelated", unrelated)],
        {"task": "分析 src/FrontendPage.java 到 BackendService 的跨仓链路"},
        name="codegraph_context",
    )

    assert [item.text for item in content][1::2] == ["frontend-result", "backend-result"]
    assert frontend.calls == [
        {"task": "分析 src/FrontendPage.java 到 BackendService 的跨仓链路"}
    ]
    assert backend.calls == [
        {"task": "分析 src/FrontendPage.java 到 BackendService 的跨仓链路"}
    ]
    assert unrelated.calls == []


def test_call_tool_ignores_common_symbol_when_distinctive_symbol_identifies_repo(
    monkeypatch, tmp_path
):
    main_path = tmp_path / "main"
    order_path = tmp_path / "orders"
    extra_path = tmp_path / "extra"
    _seed_repo_index(main_path, ["queryPage"])
    _seed_repo_index(order_path, ["AirOrderController", "queryPage"])
    _seed_repo_index(extra_path, ["queryPage"])
    main = _FakeBackend("main-result", repo=main_path)
    orders = _FakeBackend("orders-result", repo=order_path)
    extra = _FakeBackend("extra-result", repo=extra_path)

    content = _run_call(
        monkeypatch,
        [("main", main), ("orders", orders), ("extra", extra)],
        {"task": "分析 AirOrderController.queryPage 的调用链"},
        name="codegraph_context",
    )

    assert [item.text for item in content] == ["orders-result"]
    assert main.calls == []
    assert orders.calls == [{"task": "分析 AirOrderController.queryPage 的调用链"}]
    assert extra.calls == []


def test_call_tool_falls_back_to_full_fanout_without_routing_evidence(monkeypatch, tmp_path):
    main_path = tmp_path / "main"
    extra_path = tmp_path / "extra"
    _seed_repo_index(main_path, ["MainService"])
    _seed_repo_index(extra_path, ["ExtraService"])
    main = _FakeBackend("main-result", repo=main_path)
    extra = _FakeBackend("extra-result", repo=extra_path)

    content = _run_call(
        monkeypatch,
        [("main", main), ("extra", extra)],
        {"task": "分析订单业务链路"},
        name="codegraph_context",
    )

    assert [item.text for item in content][1::2] == ["main-result", "extra-result"]
    assert main.calls == [{"task": "分析订单业务链路"}]
    assert extra.calls == [{"task": "分析订单业务链路"}]


def test_node_without_indexed_symbol_returns_guidance_without_fanout(monkeypatch, tmp_path):
    main_path = tmp_path / "main"
    extra_path = tmp_path / "extra"
    _seed_repo_index(main_path, ["MainService"])
    _seed_repo_index(extra_path, ["ExtraService"])
    main = _FakeBackend("main-result", repo=main_path)
    extra = _FakeBackend("extra-result", repo=extra_path)

    content = _run_call(
        monkeypatch,
        [("main", main), ("extra", extra)],
        {"symbol": "SeaRailOrderListActions"},
        name="codegraph_node",
    )

    payload = json.loads(content[0].text)
    assert payload["code"] == "invalid_params"
    assert "codegraph_explore" in payload["error"]
    assert main.calls == []
    assert extra.calls == []


@pytest.mark.parametrize("with_fts", [True, False], ids=["fts", "legacy-index"])
def test_call_tool_rewrites_unique_unicode_symbol_prefix(
    monkeypatch, tmp_path, with_fts
):
    main_path = tmp_path / "main"
    order_path = tmp_path / "orders"
    _seed_repo_index(main_path, ["BootstrapConfiguration"], with_fts=with_fts)
    _seed_repo_index(order_path, ["空运订单查询"], with_fts=with_fts)
    main = _FakeBackend("main-result", repo=main_path)
    orders = _FakeBackend("orders-result", repo=order_path)

    content = _run_call(
        monkeypatch,
        [("main", main), ("orders", orders)],
        {"query": "空运订单"},
    )

    assert [item.text for item in content] == ["orders-result"]
    assert main.calls == []
    assert orders.calls == [{"query": "空运订单查询"}]


def test_call_tool_does_not_rewrite_ambiguous_unicode_symbol_prefix(monkeypatch, tmp_path):
    main_path = tmp_path / "main"
    order_path = tmp_path / "orders"
    _seed_repo_index(main_path, ["BootstrapConfiguration"])
    _seed_repo_index(order_path, ["订单查询空运", "订单查询海运"])
    main = _FakeBackend("main-result", repo=main_path)
    orders = _FakeBackend("orders-result", repo=order_path)

    content = _run_call(
        monkeypatch,
        [("main", main), ("orders", orders)],
        {"query": "订单查询"},
    )

    assert [item.text for item in content] == ["orders-result"]
    assert main.calls == []
    assert orders.calls == [{"query": "订单查询"}]


def test_call_tool_multi_backend_adds_repo_sections(monkeypatch):
    content = _run_call(
        monkeypatch,
        [
            ("main", _FakeBackend("main-result")),
            ("extra", _FakeBackend("extra-result")),
        ],
    )

    texts = [c.text for c in content]
    assert texts == [
        '{"repo": "main", "separator": true}',
        "main-result",
        '{"repo": "extra", "separator": true}',
        "extra-result",
    ]


def test_call_tool_multi_backend_fail_soft_when_one_repo_fails(monkeypatch):
    content = _run_call(
        monkeypatch,
        [
            ("main", _FakeBackend("main-result")),
            ("extra", _FakeBackend("extra failed", boom=True)),
        ],
    )

    texts = [c.text for c in content]
    assert "main-result" in texts
    assert "extra failed" not in texts


def test_call_tool_structured_merge_is_opt_in_and_strips_platform_arg(monkeypatch):
    main = _FakeBackend("main-result")
    extra = _FakeBackend("extra-result")
    content = _run_call(
        monkeypatch,
        [
            ("main", main),
            ("extra", extra),
        ],
        {"query": "Target", "_codev_merge": "json"},
    )

    assert len(content) == 1
    payload = json.loads(content[0].text)
    assert payload["merge"] == "codev-fanout-v1"
    assert payload["project_id"] == "demo"
    assert [r["repo"] for r in payload["repos"]] == ["main", "extra"]
    assert payload["repos"][0]["content"][0]["text"] == "main-result"
    assert payload["repos"][1]["content"][0]["text"] == "extra-result"
    assert payload["failures"] == []
    assert main.calls == [{"query": "Target"}]
    assert extra.calls == [{"query": "Target"}]


def test_call_tool_structured_merge_reports_failed_repo(monkeypatch):
    content = _run_call(
        monkeypatch,
        [
            ("main", _FakeBackend("main-result")),
            ("extra", _FakeBackend("extra failed", boom=True)),
        ],
        {"query": "Target", "_codev_merge": "structured"},
    )

    payload = json.loads(content[0].text)
    assert [r["repo"] for r in payload["repos"]] == ["main"]
    assert payload["failures"] == [{"repo": "extra", "error": "backend_call_failed"}]


def test_call_tool_project_path_selects_one_registered_repo(monkeypatch, tmp_path):
    main_path = tmp_path / "main"
    extra_path = tmp_path / "demo-web"
    main = _FakeBackend("main-result", repo=main_path)
    extra = _FakeBackend("extra-result", repo=extra_path)

    content = _run_call(
        monkeypatch,
        [("main", main), ("demo-web", extra)],
        {
            "query": "Target",
            "projectPath": r"<path-to-workspace>\demo-web",
            "_codev_merge": "structured",
        },
    )

    payload = json.loads(content[0].text)
    assert [repo["repo"] for repo in payload["repos"]] == ["demo-web"]
    assert main.calls == []
    assert extra.calls == [{"query": "Target"}]


def test_call_tool_project_path_rejects_unregistered_repo_without_leaking_path(
    monkeypatch, tmp_path
):
    secret_path = r"D:\private\not-registered"
    content = _run_call(
        monkeypatch,
        [("main", _FakeBackend("main-result", repo=tmp_path / "main"))],
        {"query": "Target", "projectPath": secret_path},
    )

    payload = json.loads(content[0].text)
    assert payload["code"] == "invalid_params"
    assert secret_path not in content[0].text


def test_trace_rejects_ambiguous_bare_symbol_before_backend_call(monkeypatch, tmp_path):
    repo = tmp_path / "demo-web"
    db = repo / ".codegraph" / "codegraph.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE nodes ("
        "id TEXT, kind TEXT, name TEXT, file_path TEXT, start_line INTEGER)"
    )
    conn.executemany(
        "INSERT INTO nodes VALUES (?,?,?,?,?)",
        [
            ("f1", "function", "handleQuery", "src/views/a/index.vue", 10),
            ("f2", "function", "handleQuery", "src/views/b/index.vue", 20),
            ("f3", "function", "loadOrders", "src/api/orders.ts", 5),
        ],
    )
    conn.commit()
    conn.close()
    backend = _FakeBackend("must-not-run", repo=repo)

    content = _run_call(
        monkeypatch,
        [("demo-web", backend)],
        {
            "from": "handleQuery",
            "to": "loadOrders",
            "projectPath": r"D:\\workspace\\demo-web",
        },
        name="codegraph_trace",
    )

    payload = json.loads(content[0].text)
    assert payload["code"] == "invalid_params"
    assert "拒绝静默选择" in payload["error"]
    assert backend.calls == []


def test_trace_executes_path_qualified_symbols_without_backend_fts(monkeypatch, tmp_path):
    repo = tmp_path / "demo-web"
    db = repo / ".codegraph" / "codegraph.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE nodes (id TEXT, kind TEXT, name TEXT, file_path TEXT, "
        "start_line INTEGER, end_line INTEGER, signature TEXT)"
    )
    conn.executemany(
        "INSERT INTO nodes VALUES (?,?,?,?,?,?,?)",
        [
            ("f1", "function", "handleQuery", "src/views/orders/index.vue", 1, 3, "()"),
            ("f2", "function", "handleQuery", "src/views/users/index.vue", 1, 3, "()"),
            ("f3", "function", "queryOrders", "src/api/orders.ts", 1, 3, "()"),
        ],
    )
    conn.execute(
        "CREATE TABLE edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT, kind TEXT)"
    )
    conn.execute("INSERT INTO edges VALUES (1, 'f1', 'f3', 'calls')")
    conn.commit()
    conn.close()
    for relative in ("src/views/orders/index.vue", "src/api/orders.ts"):
        source = repo / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("line one\nline two\nline three\n", encoding="utf-8")
    backend = _FakeBackend("must-not-run", repo=repo)

    content = _run_call(
        monkeypatch,
        [("demo-web", backend)],
        {
            "from": "orders/index/handleQuery",
            "to": "queryOrders",
            "projectPath": r"D:\\workspace\\demo-web",
        },
        name="codegraph_trace",
    )

    assert "Exact Call Path (2 symbols)" in content[0].text
    assert "src/views/orders/index.vue:1" in content[0].text
    assert backend.calls == []


def test_call_tool_fanout_runs_with_bounded_concurrency_and_stable_order(monkeypatch):
    """多仓慢调用不得串行相加，聚合输出仍保持输入仓顺序。"""
    monkeypatch.setattr(cg_server, "_FANOUT_MAX_CONCURRENCY", 2)
    monkeypatch.setattr(cg_server, "_log_usage", lambda _record: None)

    async def run() -> None:
        release = asyncio.Event()
        two_started = asyncio.Event()
        state = {"active": 0, "peak": 0}

        class _BlockingBackend(_FakeBackend):
            async def request(self, kind, name=None, args=None):
                if kind == "list":
                    return await super().request(kind, name, args)
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                if state["active"] == 2:
                    two_started.set()
                try:
                    await release.wait()
                finally:
                    state["active"] -= 1
                return await super().request(kind, name, args)

        slots = [(f"repo-{index}", _BlockingBackend(f"result-{index}")) for index in range(4)]
        monkeypatch.setattr(cg_server, "_backend_slots_for", lambda _pid: slots)
        token = cg_server._current_project_id.set("demo")
        try:
            task = asyncio.create_task(cg_server.call_tool("codegraph_search", {"query": "Target"}))
            await asyncio.wait_for(two_started.wait(), timeout=0.2)
            assert state["peak"] == 2
            release.set()
            content = await asyncio.wait_for(task, timeout=0.2)
        finally:
            cg_server._current_project_id.reset(token)

        texts = [item.text for item in content]
        assert texts[1::2] == ["result-0", "result-1", "result-2", "result-3"]

    asyncio.run(run())


def test_call_tool_fanout_timeout_reports_only_the_slow_repo(monkeypatch):
    monkeypatch.setattr(cg_server, "_FANOUT_CALL_TIMEOUT_SEC", 0.01)

    class _SlowBackend(_FakeBackend):
        async def request(self, kind, name=None, args=None):
            if kind == "list":
                return await super().request(kind, name, args)
            await asyncio.Event().wait()

    content = _run_call(
        monkeypatch,
        [
            ("main", _FakeBackend("main-result")),
            ("slow", _SlowBackend()),
        ],
        {"query": "Target", "_codev_merge": "structured"},
    )

    payload = json.loads(content[0].text)
    assert [repo["repo"] for repo in payload["repos"]] == ["main"]
    assert payload["failures"] == [{"repo": "slow", "error": "backend_call_timed_out"}]


def test_call_tool冷请求使用短响应预算(monkeypatch):
    monkeypatch.setattr(cg_server, "_COLD_INITIAL_RESPONSE_TIMEOUT_SEC", 0.01)

    class _SlowColdBackend(_FakeBackend):
        def __init__(self) -> None:
            super().__init__()
            self.alive = False
            self.warmed = False

        async def request(self, kind, name=None, args=None):
            await asyncio.Event().wait()

    started = time.monotonic()
    content = _run_call(
        monkeypatch,
        [("main", _SlowColdBackend())],
        {"query": "Target"},
        name="codegraph_explore",
    )

    elapsed = time.monotonic() - started
    assert elapsed < 0.2
    assert json.loads(content[0].text)["code"] == "upstream_unavailable"


def test_call_tool冷启动保留独立启动预算(monkeypatch):
    monkeypatch.setattr(cg_server, "_FANOUT_CALL_TIMEOUT_SEC", 0.01)
    monkeypatch.setattr(cg_server, "DEFAULT_BACKEND_STARTUP_TIMEOUT_SEC", 0.05)

    class _ColdBackend(_FakeBackend):
        def __init__(self) -> None:
            super().__init__("ready")
            self.ready = False
            self.alive = False

        async def request(self, kind, name=None, args=None):
            await asyncio.sleep(0.02)
            self.ready = True
            return await super().request(kind, name, args)

    content = _run_call(
        monkeypatch,
        [("main", _ColdBackend())],
        {"query": "SeaRailOrderListActions"},
        name="codegraph_explore",
    )

    assert [item.text for item in content] == ["ready"]


def test_call_tool单后端异常不向MCP返回底层详情(monkeypatch):
    secret = "/private/path token=不应回显"

    content = _run_call(monkeypatch, [("main", _FakeBackend(secret, boom=True))])

    assert secret not in content[0].text
    payload = json.loads(content[0].text)
    assert payload["code"] == "internal"


def test_call_tool后端错误内容在普通与结构化聚合中均脱敏(monkeypatch):
    secret = "/private/backend/error token=不应回显"

    plain = _run_call(
        monkeypatch,
        [("main", _FakeBackend(secret, is_error=True))],
    )
    structured = _run_call(
        monkeypatch,
        [("main", _FakeBackend(secret, is_error=True))],
        {"_codev_merge": "structured"},
    )

    assert secret not in "".join(item.text for item in plain)
    assert secret not in structured[0].text


def test_backend_slots_for_uses_repo_specs_with_existing_codegraph_db(tmp_path, monkeypatch):
    main = tmp_path / "main"
    main.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    for repo in (main, extra):
        db = repo / ".codegraph" / "codegraph.db"
        db.parent.mkdir(parents=True)
        db.write_bytes(b"")
    specs = [
        RepoSpec(root=main, tag="", is_main=True, source_project_id="demo"),
        RepoSpec(root=extra, tag="extra", is_main=False, source_project_id="extra-demo"),
    ]
    monkeypatch.setattr(cg_server, "project_repo_specs", lambda pid: specs)
    cg_server._backends.clear()

    slots = cg_server._backend_slots_for("demo")

    assert [(label, be.pid, be.repo) for label, be in slots] == [
        ("main", "demo", main),
        ("extra", "demo:extra", extra),
    ]


def test_backend_slots_for_skips_repo_without_codegraph_db(tmp_path, monkeypatch):
    main = tmp_path / "main"
    main.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    db = main / ".codegraph" / "codegraph.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"")
    specs = [
        RepoSpec(root=main, tag="", is_main=True, source_project_id="demo"),
        RepoSpec(root=extra, tag="extra", is_main=False, source_project_id="extra-demo"),
    ]
    monkeypatch.setattr(cg_server, "project_repo_specs", lambda pid: specs)
    cg_server._backends.clear()

    slots = cg_server._backend_slots_for("demo")

    assert [(label, be.pid, be.repo) for label, be in slots] == [("main", "demo", main)]
