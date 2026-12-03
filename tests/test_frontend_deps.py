"""前端组件依赖扫描测试 —— mock dependency-cruiser 输出, 验解析 / 建边 / fail-soft。

scan_frontend_deps 接外部 node 工具(dependency-cruiser)。单测不跑真 node, monkeypatch
_node_available / _frontend_roots / _run_depcruise, 只验"JSON modules -> 节点+边"的解析逻辑
+ fail-soft(无 node / 工具挂)。真实端到端在 platform 仓人工验证(已确认 PermissionButton→12 页面)。
"""
from __future__ import annotations

import os
import subprocess
import time

from codev_platform.plugins.builtin._stack_scan import frontend_deps as fd
from codev_platform.graph.schema import EdgeKind, NodeKind

_FAKE = {
    "modules": [
        {"source": "src/pages/foo/index.tsx",
         "dependencies": [{"resolved": "src/components/Btn.tsx"}]},
        {"source": "src/components/Btn.tsx",
         "dependencies": [{"resolved": "src/components/Base.tsx"},
                          {"resolved": "antd"}]},  # 外部包 -> 不建边
        {"source": "src/components/Base.tsx", "dependencies": []},
    ]
}


def test_no_node_skips(monkeypatch, tmp_path):
    monkeypatch.setattr(fd, "_node_available", lambda: False)
    assert fd.scan_frontend_deps(tmp_path, "proj") == ([], [])


def test_depcruise_failure_skips(monkeypatch, tmp_path):
    monkeypatch.setattr(fd, "_node_available", lambda: True)
    monkeypatch.setattr(fd, "_frontend_roots", lambda repo: [tmp_path / "web"])
    monkeypatch.setattr(fd, "_run_depcruise", lambda front, pid: None)  # 工具挂
    assert fd.scan_frontend_deps(tmp_path, "proj") == ([], [])


def test_depcruise_timeout_uses_process_tree_and_cleans_temp_config(monkeypatch, tmp_path):
    _touch(tmp_path / "src" / "App.vue")
    monkeypatch.setattr(fd, "_depcruise_base", lambda _front: ["npx", "dependency-cruiser@17"])
    monkeypatch.setattr(fd, "_cache_file", lambda _project_id, _front: None)
    observed: dict[str, object] = {}

    def _timeout(args, **kwargs):
        observed["args"] = args
        observed.update(kwargs)
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(fd, "run_tree", _timeout)

    assert fd._run_depcruise(tmp_path, "proj") is None
    assert observed["timeout"] == fd._TIMEOUT_S
    assert observed["capture_output"] is True
    assert observed["shell"] is False
    assert not list(tmp_path.glob(".dependency-cruiser.codev.*.cjs"))


def test_parse_nodes_and_edges(monkeypatch, tmp_path):
    monkeypatch.setattr(fd, "_node_available", lambda: True)
    monkeypatch.setattr(fd, "_frontend_roots", lambda repo: [tmp_path / "web"])
    monkeypatch.setattr(fd, "_run_depcruise", lambda front, pid: _FAKE)
    nodes, edges = fd.scan_frontend_deps(tmp_path, "proj")

    assert len(nodes) == 3
    assert all(n.kind == NodeKind.FRONTEND_MODULE.value for n in nodes)
    # front_rel="web" 拼进 file 路径(monorepo 下相对 repo 稳定锚)。
    assert all(n.file.startswith("web/src/") for n in nodes)
    # is_page: 只有 pages/ 下的页面。
    pages = [n for n in nodes if n.meta["is_page"]]
    assert len(pages) == 1 and "pages/foo/index" in pages[0].file
    # 边: foo->Btn, Btn->Base; Btn->antd(外部 src_set 外)不建。
    assert len(edges) == 2
    assert all(e.kind == EdgeKind.IMPORTS.value for e in edges)
    assert all(e.meta.get("via") == "dependency-cruiser" for e in edges)
    targets = {e.target for e in edges}
    assert not any("antd" in t for t in targets)


def test_external_and_hidden_modules_are_not_modeled(monkeypatch, tmp_path):
    data = {
        "modules": [
            {"source": "src/App.vue", "dependencies": []},
            {
                "source": "@scope/missing-package",
                "couldNotResolve": True,
                "dependencies": [],
            },
            {
                "source": "node_modules/pkg/index.js",
                "matchesDoNotFollow": True,
                "dependencies": [],
            },
            {"source": ".opencode/plugin.ts", "dependencies": []},
        ]
    }
    monkeypatch.setattr(fd, "_node_available", lambda: True)
    monkeypatch.setattr(fd, "_frontend_roots", lambda repo: [tmp_path / "web"])
    monkeypatch.setattr(fd, "_run_depcruise", lambda front, pid: data)

    nodes, edges = fd.scan_frontend_deps(tmp_path, "proj")

    assert [node.file for node in nodes] == ["web/src/App.vue"]
    assert edges == []


_FAKE_VUE = {
    "modules": [
        {"source": "src/views/Home.vue",
         "dependencies": [{"resolved": "src/components/Menu.vue"}]},
        {"source": "src/components/Menu.vue", "dependencies": []},
        {"source": "src/views/orders/OrderListConfig.ts", "dependencies": []},
        {"source": "src/views/orders/components/OrderDialog.vue", "dependencies": []},
        {"source": "src/views/orders/__tests__/OrderList.spec.ts", "dependencies": []},
    ]
}


def test_vue_views_treated_as_page(monkeypatch, tmp_path):
    # vue 工程: .vue 组件 + views/ 当页面(react 用 pages/, vue 多用 views/)。
    monkeypatch.setattr(fd, "_node_available", lambda: True)
    monkeypatch.setattr(fd, "_frontend_roots", lambda repo: [tmp_path / "app"])
    monkeypatch.setattr(fd, "_run_depcruise", lambda front, pid: _FAKE_VUE)
    nodes, edges = fd.scan_frontend_deps(tmp_path, "proj")
    home = next(n for n in nodes if "Home.vue" in n.id)
    menu = next(n for n in nodes if "Menu.vue" in n.id)
    assert home.meta["is_page"] is True       # views/ => 页面
    assert menu.meta["is_page"] is False       # components/ => 非页面
    assert next(n for n in nodes if "OrderListConfig.ts" in n.id).meta["is_page"] is False
    assert next(n for n in nodes if "OrderDialog.vue" in n.id).meta["is_page"] is False
    assert not any("OrderList.spec.ts" in n.id for n in nodes)
    assert len(edges) == 1                      # Home renders Menu


def test_reverse_component_to_page(monkeypatch, tmp_path):
    # 验证反向可达: Base 组件 -> 被 Btn 用 -> 被 foo 页面用 => 影响 foo 页面。
    monkeypatch.setattr(fd, "_node_available", lambda: True)
    monkeypatch.setattr(fd, "_frontend_roots", lambda repo: [tmp_path / "web"])
    monkeypatch.setattr(fd, "_run_depcruise", lambda front, pid: _FAKE)
    nodes, edges = fd.scan_frontend_deps(tmp_path, "proj")
    nm = {n.id: n for n in nodes}
    rev: dict[str, list[str]] = {}
    for e in edges:
        rev.setdefault(e.target, []).append(e.source)
    base = next(n for n in nodes if "Base.tsx" in n.id)
    seen, stack, affected = set(), [base.id], set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        for s in rev.get(cur, []):
            if nm[s].meta["is_page"]:
                affected.add(s)
            stack.append(s)
    assert len(affected) == 1
    assert "pages/foo" in nm[next(iter(affected))].file


# ---- 通用前端结构检测(不写死 src+tsconfig): React/Vue src 与 uni-app pages 都认 ----

def _touch(p, content="x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def test_component_dirs_detects_src_and_uniapp_pages(tmp_path):
    # 标准 src 结构
    std = tmp_path / "web"
    _touch(std / "src" / "App.vue")
    assert "src" in fd._component_dirs(std)
    # uni-app: pages/ + components/(无 src)
    uni = tmp_path / "mobile"
    _touch(uni / "pages" / "index" / "index.vue")
    _touch(uni / "components" / "Foo.vue")
    dirs = fd._component_dirs(uni)
    assert "pages" in dirs and "components" in dirs and "src" not in dirs


def test_source_dirs_excludes_hidden_tool_directories(tmp_path):
    _touch(tmp_path / "src" / "App.vue")
    _touch(tmp_path / ".opencode" / "plugin.ts")
    _touch(tmp_path / ".claude" / "hook.js")

    assert fd._source_dirs(tmp_path) == ["src"]


def test_frontend_roots_finds_uniapp_without_tsconfig(tmp_path):
    # 一项目挂两个结构各异的前端: 标准 web(src+tsconfig) + uni-app(pages, 无 tsconfig)
    _touch(tmp_path / "web" / "package.json", "{}")
    _touch(tmp_path / "web" / "tsconfig.json", "{}")
    _touch(tmp_path / "web" / "src" / "App.vue")
    _touch(tmp_path / "mobile" / "package.json", "{}")
    _touch(tmp_path / "mobile" / "pages" / "i.vue")
    roots = {r.name for r in fd._frontend_roots(tmp_path)}
    assert roots == {"web", "mobile"}        # 两个都检测到(旧版只认 src+tsconfig 会漏 mobile)


def test_resolve_setup_uses_project_tsconfig(tmp_path):
    _touch(tmp_path / "tsconfig.json", "{}")
    block, tmps = fd._resolve_setup(tmp_path)
    assert "tsconfig.json" in block and tmps == []   # 用项目自带, 无临时文件


def test_resolve_setup_synthesizes_jsconfig_for_uniapp(tmp_path):
    # 无 ts/jsconfig → 合成临时 jsconfig 解 @/ alias, 返回待清理文件
    block, tmps = fd._resolve_setup(tmp_path)
    assert len(tmps) == 1 and tmps[0].exists()
    import json as _j
    cfg = _j.loads(tmps[0].read_text(encoding="utf-8"))
    assert cfg["compilerOptions"]["paths"]["@/*"] == ["./*"]   # 无 src → @ 指向根
    for t in tmps:
        t.unlink()


def test_cold_path_timeout_budget_allows_big_repo():
    # demo-web 实测 1803.5s 总耗时贴 1800 线(2026-12-03 复测); 上限 2400s 留 30% 边距
    assert fd._TIMEOUT_S == 2400


def test_depcruise_runs_with_cache_dir_in_data_area(monkeypatch, tmp_path):
    _touch(tmp_path / "src" / "App.vue")
    monkeypatch.setattr(fd, "_depcruise_base", lambda _front: ["npx", "dependency-cruiser@17"])
    monkeypatch.setattr(fd, "_cache_file", lambda _pid, _front: tmp_path / "cache" / "proj__abc.json")
    observed: dict[str, object] = {}

    def _ok(args, **kwargs):
        observed["args"] = args

        class _P:
            returncode = 0
            stdout = '{"modules": []}'
            stderr = ""

        return _P()

    monkeypatch.setattr(fd, "run_tree", _ok)
    assert fd._run_depcruise(tmp_path, "proj") == {"modules": []}

    cache_flags = [a for a in observed["args"] if a.startswith("--cache=")]
    expected = tmp_path / "cache" / "depcruise" / "proj__abc"
    assert cache_flags == [f"--cache={expected}"]
    assert expected.is_dir()  # 缓存目录落平台 data 区布局, 不污染业务仓


def test_depcruise_omits_cache_flag_when_cache_dir_unavailable(monkeypatch, tmp_path):
    _touch(tmp_path / "src" / "App.vue")
    monkeypatch.setattr(fd, "_depcruise_base", lambda _front: ["npx", "dependency-cruiser@17"])
    monkeypatch.setattr(fd, "_cache_file", lambda _pid, _front: None)  # data 区不可用
    observed: dict[str, object] = {}

    def _ok(args, **kwargs):
        observed["args"] = args

        class _P:
            returncode = 0
            stdout = '{"modules": []}'
            stderr = ""

        return _P()

    monkeypatch.setattr(fd, "run_tree", _ok)
    assert fd._run_depcruise(tmp_path, "proj") == {"modules": []}
    assert not any(a.startswith("--cache") for a in observed["args"])


def test_failure_baseline_blocks_repeat_cost(tmp_path, monkeypatch):
    """失败基线语义：src 未变且上次失败 → 不重复付费全量（data=None 占位返回 None）。"""
    import json as _j

    def _no_spawn(*_a, **_k):  # pragma: no cover - 触发即失败
        raise AssertionError("失败基线命中后不得 spawn depcruise")

    monkeypatch.setattr(fd, "_depcruise_base", lambda _f: ["npx", "x"])
    monkeypatch.setattr(fd, "run_tree", _no_spawn)
    monkeypatch.setattr(fd, "_cache_file", lambda _pid, _f: tmp_path / "base.json")
    fp = fd._src_fingerprint(tmp_path)
    (tmp_path / "base.json").write_text(
        _j.dumps({"fingerprint": fp, "data": None, "note": "TimeoutExpired(...)"}), encoding="utf-8")
    assert fd._run_depcruise(tmp_path, "proj") is None


def test_success_cache_hit_returns_data_without_spawn(tmp_path, monkeypatch):
    """成功缓存命中路径（机制铁证）：指纹一致 → 直接回 data，零 spawn。"""
    import json as _j

    def _no_spawn(*_a, **_k):  # pragma: no cover - 触发即失败
        raise AssertionError("成功缓存命中后不得 spawn depcruise")

    monkeypatch.setattr(fd, "_depcruise_base", lambda _f: ["npx", "x"])
    monkeypatch.setattr(fd, "run_tree", _no_spawn)
    monkeypatch.setattr(fd, "_cache_file", lambda _pid, _f: tmp_path / "base.json")
    fp = fd._src_fingerprint(tmp_path)
    data = {"modules": [{"source": "src/a.ts", "dependencies": []}]}
    (tmp_path / "base.json").write_text(
        _j.dumps({"fingerprint": fp, "data": data}), encoding="utf-8")
    assert fd._run_depcruise(tmp_path, "proj") == data


def test_sweep_stale_runner_artifacts(tmp_path):
    """>2h 的扫描残留（被杀进程遗留）被清；新鲜配置与无关文件不动（防并发误删）。"""
    stale = time.time() - 10000
    old_cfg = tmp_path / ".dependency-cruiser.codev.111.cjs"
    old_cfg.write_text("x", encoding="utf-8")
    os.utime(old_cfg, (stale, stale))
    old_js = tmp_path / ".jsconfig.codev.333.json"
    old_js.write_text("{}", encoding="utf-8")
    os.utime(old_js, (stale, stale))
    fresh_cfg = tmp_path / ".dependency-cruiser.codev.222.cjs"
    fresh_cfg.write_text("y", encoding="utf-8")
    keep = tmp_path / "keep.txt"
    keep.write_text("z", encoding="utf-8")

    fd._sweep_stale_runner_artifacts(tmp_path)

    assert not old_cfg.exists()
    assert not old_js.exists()
    assert fresh_cfg.exists()
    assert keep.exists()
