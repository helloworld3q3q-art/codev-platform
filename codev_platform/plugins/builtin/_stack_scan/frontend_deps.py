"""前端模块依赖扫描 —— 接 dependency-cruiser(成熟工具)产前端组件依赖图。

为何接外部工具而非手写(2026-06-04 验证教训): 前端模块解析(`@/` alias / barrel re-export /
index 省略 / 扩展名)是出了名的坑, 手写正则做不对; codegraph 又只把 import 记到模块级、不解析
alias(实测公共组件 incoming 仅 contains, 答不了"改组件→影响哪些页面")。dependency-cruiser 读
tsconfig paths 解 alias, 输出已 resolve 的模块依赖图 —— 这是该 codegraph 盲区的正解, 不造轮子。

产出: frontend_component 节点(每个 src 模块, meta.is_page 标 pages/ 下的页面)+ renders 边
(A import B => A --renders--> B)。反向遍历 renders 到 is_page 节点 = "改这个组件影响哪些页面"。

🔑 关键配置(实测): 必须用 **--config 文件**设 `tsConfig.fileName` 才启用 tsconfig-paths resolver
解 `@/` alias(`--ts-config` CLI flag 不解, 实测 platform 仓依赖边 7 vs 524)。

fail-soft: 无 node/npx / depcruise 跑失败 / 无前端子目录 => 返回空, 绝不拖垮 ingest。
性能: spawn node + 首跑 npx 下载 dependency-cruiser(~分钟级), 故由独立 pass 调、非每插件必跑。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path, PurePosixPath

from codev_platform.core.process_tree import run_tree
from codev_platform.graph.schema import EdgeKind, GraphEdge, GraphNode, NodeKind

from ._common import _has_file_with_suffix, _rel, logger
from .page_classification import is_frontend_page, is_test_source

# depcruise config 模板: alias 解析**不写死 tsconfig** —— 随项目实际用的配置走(tsconfig/jsconfig
# 解 tsconfig-paths;都没有的 uni-app 等用 enhancedResolveOptions.alias `@/`→根)。这样一个项目下
# 结构各异的多个前端(React src+tsconfig / Vue src / uni-app pages 无 ts)都能扫到依赖, 不只 src 一种。
# {include}=includeOnly 正则; {resolve}=tsConfig 段(指向项目自带 ts/jsconfig 或合成的临时 jsconfig
# 解 `@/` alias —— depcruise 的 alias 只认 tsConfig/webpackConfig, enhancedResolveOptions 不收 alias)。
_DEPCRUISE_CONFIG_TMPL = """module.exports = {{
  options: {{
    doNotFollow: {{ path: "node_modules" }},
    includeOnly: "{include}",
    {resolve}
    enhancedResolveOptions: {{ extensions: [".ts", ".tsx", ".js", ".jsx", ".vue", ".json", ".d.ts"] }}
  }}
}};
"""

# 组件源目录候选: 覆盖 React/Vue 的 src、uni-app 的 pages、以及 components/common/store/views 等。
# 检测"哪些目录真有组件"而非写死 src —— 一前端多结构、一项目多前端都通用。
_COMPONENT_DIRS = ("src", "pages", "components", "common", "store", "views", "app")


def _component_dirs(front: Path) -> list[str]:
    """该前端根下真正含组件(.vue/.tsx/.jsx)的源目录(相对根)。仅用于**识别**是否前端根。空=非前端根。"""
    out: list[str] = []
    for c in _COMPONENT_DIRS:
        d = front / c
        if d.is_dir() and any(_has_file_with_suffix(d, s) for s in (".vue", ".tsx", ".jsx")):
            out.append(c)
    return out


_SOURCE_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".vue")
# 扫描时排除的非源码顶层目录(静态资源 / 产物)。
_NON_SRC_DIRS = frozenset({"static", "public", "dist", "build", "assets", "unpackage"})


def _source_dirs(front: Path) -> list[str]:
    """该前端根下**所有含源文件(.js/.ts/.vue...)的顶层目录** —— 比组件目录广。

    组件 import 的共享模块(如 API 常量 `common/js/URL.js`)常在非组件目录(common/utils/api...),
    若扫描只盯组件目录, 这些共享模块不入图 → 组件→共享模块→api_call 断链, api_call 全悬空、前端
    连不到后端。故扫描范围用本函数(广), 识别前端根才用 _component_dirs(窄)。"""
    out: list[str] = []
    if not front.is_dir():
        return out
    for d in sorted(front.iterdir()):
        if (
            not d.is_dir()
            or d.name.startswith(".")
            or d.name in _SKIP_PARTS
            or d.name in _NON_SRC_DIRS
        ):
            continue
        if any(_has_file_with_suffix(d, s) for s in _SOURCE_SUFFIXES):
            out.append(d.name)
    return out


def _resolve_setup(front: Path) -> tuple[str, list[Path]]:
    """alias 解析配置(随项目实际 config 走, 不写死 tsconfig)。返回 (tsConfig 配置段, 待清理临时文件)。

    - 项目自带 tsconfig.json / jsconfig.json → 直接用(tsconfig-paths 解 `@/` 等)。
    - 都没有(uni-app 等)→ 合成临时 jsconfig: `@/*` → src/(有 src)否则项目根。depcruise alias
      只认 tsConfig/webpackConfig, 故走合成 jsconfig 这条(临时文件跑完即删, 不污染用户仓)。"""
    for cfg in ("tsconfig.json", "jsconfig.json"):
        if (front / cfg).is_file():
            return (f"tsConfig: {{ fileName: {json.dumps(cfg)} }},\n    tsPreCompilationDeps: true,", [])
    base = "./src/*" if (front / "src").is_dir() else "./*"
    syn = front / f".jsconfig.codev.{os.getpid()}.json"
    syn.write_text(
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": [base]}}}),
        encoding="utf-8")
    return (f"tsConfig: {{ fileName: {json.dumps(syn.name)} }},", [syn])
_DEPCRUISE_PKG = "dependency-cruiser@17"  # pin major(17 = 当前最新). ⚠️ 勿降 16: 实测 16.10.4
# 解析不全(platform 依赖边 254 vs 17.4.3 的 524, barrel/re-export 传递链断 → 反向"影响页面"全空)
_TIMEOUT_S = 2400  # 冷路径含 npx 下载 + 大仓全量析(demo-web 实测 1803.5s 贴 1800 线) → 40 分钟, 30% 安全边距
_SKIP_PARTS = frozenset({"node_modules", ".umi", ".umi-production", ".git", "dist", "build"})


def _is_local_source_module(module: dict) -> bool:
    """只接受 dependency-cruiser 已解析到仓内源码的模块。"""
    source = module.get("source")
    if not isinstance(source, str) or not source:
        return False
    if any(module.get(flag) for flag in ("coreModule", "couldNotResolve", "matchesDoNotFollow")):
        return False
    path = PurePosixPath(source.replace("\\", "/"))
    parts = path.parts
    if (
        path.is_absolute()
        or not parts
        or ":" in parts[0]
        or ".." in parts
        or parts[0].startswith(".")
        or _SKIP_PARTS.intersection(parts)
        or path.suffix.lower() not in _SOURCE_SUFFIXES
    ):
        return False
    return not is_test_source(path.as_posix())


def _node_available() -> bool:
    return shutil.which("npx") is not None


def _depcruise_base(front: Path) -> list[str] | None:
    """depcruise 命令前缀: 优先前端**预装**(node_modules/.bin, 快+离线), 否则 npx --yes 下载。

    无 node/npx 返回 None。生产应在前端仓 / 平台预装 dependency-cruiser, 避免每次 ingest 联网。
    """
    for binname in ("depcruise.cmd", "depcruise"):
        local = front / "node_modules" / ".bin" / binname
        if local.exists():
            return ["cmd", "/c", str(local)] if binname.endswith(".cmd") else [str(local)]
    npx = shutil.which("npx")
    if not npx:
        return None
    prefix = ["cmd", "/c", npx] if npx.lower().endswith((".cmd", ".bat")) else [npx]
    return [*prefix, "--yes", _DEPCRUISE_PKG]


def _src_fingerprint(front: Path) -> str:
    """组件目录下前端源文件 (rel, mtime_ns, size) 聚合 hash —— 快(不读内容), 文件增删改即变。
    覆盖实际组件目录(src/pages/...)而非写死 src, 否则 uni-app(pages/)缓存指纹恒空永不刷新。"""
    import hashlib
    h = hashlib.sha256()
    for c in _source_dirs(front):
        for f in sorted((front / c).rglob("*")):
            if f.suffix not in (".ts", ".tsx", ".js", ".jsx", ".vue") or _SKIP_PARTS & set(f.parts):
                continue
            try:
                st = f.stat()
            except OSError:
                continue
            h.update(f"{f.relative_to(front)}:{st.st_mtime_ns}:{st.st_size}\n".encode())
    return h.hexdigest()


def _cache_file(project_id: str, front: Path) -> Path | None:
    """缓存 JSON(平台 data 下, per pid+front)。data 不可写 → None(退回每次全量, 不影响正确性)。"""
    try:
        import hashlib
        from codev_platform.core.paths import data_root
        key = hashlib.sha256(str(front).encode()).hexdigest()[:12]
        d = data_root() / "frontend_deps_cache"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{project_id}__{key}.json"
    except OSError:
        return None


def _depcruise_cache_dir(project_id: str, front: Path) -> Path | None:
    """depcruise 自带 --cache 目录(平台 data 区, 不污染业务仓); 不可用 -> None(退化为无缓存)。

    治冷路径(源码变更后): depcruise 只重析变更文件, 与上面的结果级缓存(未变免跑)互补。
    """
    cf = _cache_file(project_id, front)
    if cf is None:
        return None
    try:
        d = cf.parent / "depcruise" / cf.stem
        d.mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        return None


def _frontend_roots(repo: Path) -> list[Path]:
    """找前端项目根: 有 package.json **且**某组件目录(src/pages/components...)下有 .vue/.tsx/.jsx。

    不再写死"tsconfig + src/"(那漏掉 uni-app=pages/无tsconfig、Vue 无 ts 等结构 —— 一项目挂
    多个结构各异的前端时它们都得能扫到)。os.walk + 原地剪枝 node_modules/.git/dist(rglob 进
    node_modules 在 monorepo 上巨慢)。找到一个前端根后不再下钻其子目录(避免把它的子目录也当根)。
    """
    import os
    roots: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_PARTS]  # 原地剪枝, 不下钻这些
        if "package.json" not in filenames:
            continue
        d = Path(dirpath)
        if _component_dirs(d):
            roots.append(d)
            dirnames[:] = []   # 已是前端根 → 不再下钻子目录当独立根
    return roots


def _write_failure_baseline(cf: Path | None, fp: str, *, note: str) -> None:
    """失败/超时也写基线(指纹+原因): 同指纹下一轮不再重复全量分析(治 30min/轮 depcruise 超时税)。

    语义: 基线只挡"未变更的重复付费"; 源码变更(指纹变)自动重扫; 强制重试删本文件即可。
    """
    if cf is None:
        return
    try:
        cf.write_text(
            json.dumps({"fingerprint": fp, "data": None, "note": note}),
            encoding="utf-8")
    except OSError:
        pass


_STALE_RUNNER_ARTIFACT_PREFIXES = (".dependency-cruiser.codev.", ".jsconfig.codev.")
_STALE_RUNNER_ARTIFACT_MAX_AGE_SEC = 7200


def _sweep_stale_runner_artifacts(front: Path) -> None:
    """清扫被杀进程遗留的扫描临时配置（>2h 年龄门槛防误删并发活配置）；best-effort。"""
    try:
        cutoff = time.time() - _STALE_RUNNER_ARTIFACT_MAX_AGE_SEC
        entries = list(front.iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.name.startswith(_STALE_RUNNER_ARTIFACT_PREFIXES):
            continue
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                entry.unlink(missing_ok=True)
        except OSError:
            continue


def _run_depcruise(front: Path, project_id: str) -> dict | None:
    """在前端根跑 dependency-cruiser, 回解析后的 JSON(modules);失败返回 None(fail-soft)。

    优先用前端预装的 depcruise(否则 npx --yes 下载)。**fingerprint 缓存**: src 文件 mtime/size
    没变 → 直接返回上次结果, 跳过整个 depcruise spawn(省每次 reindex ~分钟级; dependency-cruiser
    内置 --cache 实测不省 spawn, 故自管)。config 用临时文件(含 pid 防并发), 跑完即删。
    """
    base = _depcruise_base(front)
    if base is None:
        return None
    fp = _src_fingerprint(front)
    cf = _cache_file(project_id, front)
    if cf is not None and cf.exists():
        try:
            cached = json.loads(cf.read_text(encoding="utf-8"))
            if cached.get("fingerprint") == fp:
                if cached.get("data") is not None:
                    return cached["data"]  # 命中: src 未变, 跳过整个 depcruise
                # 失败基线命中: src 未变且上次未成功 → 不再重复付费全量分析
                logger.info(
                    "[frontend_deps] src 未变且上次分析未成功(%s), 跳过重复全量; 强制重试: 删基线 %s",
                    cached.get("note") or "failed", cf.name)
                return None
        except (OSError, ValueError):
            pass  # 缓存损坏 → 重跑
    dirs = _source_dirs(front)                       # 扫描范围用**全部源码目录**(含共享模块目录)
    if not dirs:
        return None
    include = "^(" + "|".join(dirs) + ")"            # includeOnly 覆盖全部源码目录, 不写死 ^src
    ts_cfg, _tmp = _resolve_setup(front)
    scan_glob = (dirs[0] + "/**/*.{ts,tsx,jsx,js,vue}") if len(dirs) == 1 \
        else "{" + ",".join(dirs) + "}/**/*.{ts,tsx,jsx,js,vue}"
    cfg = front / f".dependency-cruiser.codev.{os.getpid()}.cjs"
    try:
        cfg.write_text(
            _DEPCRUISE_CONFIG_TMPL.format(include=include, resolve=ts_cfg),
            encoding="utf-8")
        cache_dir = _depcruise_cache_dir(project_id, front)
        cache_args = [f"--cache={cache_dir}"] if cache_dir is not None else []
        proc = run_tree(
            [*base, "--config", cfg.name, *cache_args, "--output-type", "json", scan_glob],
            cwd=str(front), capture_output=True, text=True, encoding="utf-8",
            timeout=_TIMEOUT_S, shell=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            logger.warning("[frontend_deps] depcruise rc=%s at %s: %s",
                           proc.returncode, front, (proc.stderr or "").strip()[:300])
            _write_failure_baseline(cf, fp, note=f"rc={proc.returncode}")
            return None
        data = json.loads(proc.stdout)
        if cf is not None:
            try:
                cf.write_text(json.dumps({"fingerprint": fp, "data": data}), encoding="utf-8")
            except OSError:
                pass  # 缓存写失败不影响结果
        return data
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.warning("[frontend_deps] depcruise failed at %s: %r", front, exc)
        _write_failure_baseline(cf, fp, note=repr(exc)[:120])
        return None
    finally:
        cfg.unlink(missing_ok=True)
        for t in _tmp:                       # 合成的临时 jsconfig(若有)清理, 不污染用户仓
            t.unlink(missing_ok=True)


def scan_frontend_deps(
    repo: Path, project_id: str,
) -> tuple[list[GraphNode], list[GraphEdge]]:
    """扫前端组件依赖图: frontend_component 节点 + renders 边(A import B => A renders B)。

    fail-soft: 无 node/npx 或工具跑挂 => 返回 ([], [])。多前端根(monorepo)各扫各的并合并。
    """
    if not _node_available():
        logger.info("[frontend_deps] npx not found, skip frontend dep scan")
        return [], []

    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    seen_node: set[str] = set()
    for front in _frontend_roots(repo):
        _sweep_stale_runner_artifacts(front)
        data = _run_depcruise(front, project_id)
        if not data:
            continue
        front_rel = _rel(front, repo)  # 前端根相对 repo(monorepo 下如 apps/demo-web)
        mods = [
            module
            for module in data.get("modules", [])
            if _is_local_source_module(module)
        ]
        # module.source 相对前端根; 拼 front_rel 成相对 repo 的稳定路径作 node 锚。
        src_set = {m.get("source") for m in mods}
        for m in mods:
            src = m.get("source")
            if not src:
                continue
            nid = _comp_id(project_id, front_rel, src)
            if nid not in seen_node:
                seen_node.add(nid)
                nodes.append(_comp_node(project_id, front_rel, src, nid))
            for dep in m.get("dependencies", []):
                tgt = dep.get("resolved")
                if not tgt or tgt not in src_set:
                    continue  # 只连 src 内部依赖(外部包 / 类型不建边)
                edges.append(GraphEdge(
                    source=nid,
                    target=_comp_id(project_id, front_rel, tgt),
                    kind=EdgeKind.IMPORTS.value,
                    meta={"via": "dependency-cruiser"},
                ))
    return nodes, edges


def _comp_id(project_id: str, front_rel: str, source: str) -> str:
    path = f"{front_rel}/{source}" if front_rel not in ("", ".") else source
    return f"{project_id}:frontend_component:{path}"


def _comp_node(project_id: str, front_rel: str, source: str, nid: str) -> GraphNode:
    path = f"{front_rel}/{source}" if front_rel not in ("", ".") else source
    # 组件名 = 文件名去扩展; index.* 用父目录名(barrel 约定, 同 scan_react_pages 命名 +
    # agent 直觉: 查 "PermissionButton" 而非 "PermissionButton.tsx", 一堆 index 也可辨识)。
    stem = source.rsplit("/", 1)[-1]
    base = stem.rsplit(".", 1)[0] if "." in stem else stem
    if base == "index":
        segs = source.rstrip("/").split("/")
        name = segs[-2] if len(segs) >= 2 else base
    else:
        name = base
    return GraphNode(
        id=nid,
        kind=NodeKind.FRONTEND_MODULE.value,
        name=name,
        project_id=project_id,
        file=path,
        language="typescript",
        meta={"is_page": is_frontend_page(source)},
    )
