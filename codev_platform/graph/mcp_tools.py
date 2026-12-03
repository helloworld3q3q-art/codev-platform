"""Graph MCP 的工具清单与输入契约。"""
from __future__ import annotations

from mcp.types import Tool


_REF_SCHEMA = {
    "type": "object",
    "properties": {"ref": {"type": "string", "description": "节点 id 或 name"}},
    "required": ["ref"],
}


def _str_schema(field: str, description: str) -> dict:
    return {
        "type": "object",
        "properties": {field: {"type": "string", "description": description}},
        "required": [field],
    }


def _impact_schema(field: str, description: str) -> dict:
    return {
        "type": "object",
        "properties": {
            field: {"type": "string", "description": description},
            "certain_only": {
                "type": "boolean",
                "description": (
                    "true 时仅返回高置信结构依赖；默认 false，同时返回确定依赖与动态/启发式候选，"
                    "候选带 certain=false 和 candidateReason"
                ),
            },
        },
        "required": [field],
    }


def _page_dependencies_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "page": {
                "type": "string",
                "description": "前端页面或组件 id/name/file",
            },
            "max_depth": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "description": "最大遍历深度，默认 10",
            },
            "layers": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": ["frontend", "backend", "database", "other"],
                },
                "uniqueItems": True,
                "description": "只返回指定层；不会截断抵达这些层所需的中间遍历",
            },
            "kinds": {
                "type": "array",
                "items": {"type": "string"},
                "uniqueItems": True,
                "description": "只返回指定节点 kind",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "description": "全局返回上限，默认 50",
            },
        },
        "required": ["page"],
    }


def _resource_content_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "resource": {
                "type": "string",
                "description": "resource 节点 id、精确 name、resource key 或已建模 file",
            },
            "start_line": {
                "type": "integer",
                "minimum": 1,
                "description": "可选起始行；默认从 resource 声明行开始",
            },
            "line_count": {
                "type": "integer",
                "minimum": 1,
                "maximum": 240,
                "description": "返回行数，默认 120，最大 240",
            },
        },
        "required": ["resource"],
    }


def graph_tools() -> list[Tool]:
    """返回稳定排序的 Graph MCP 工具契约。"""
    return [
        Tool(
            name="find_impact",
            description="改某节点后反向查跨层影响；默认含明确标记的动态候选，certain_only 可只看确定依赖",
            inputSchema=_impact_schema("ref", "节点 id 或 name"),
        ),
        Tool(
            name="find_impact_paths",
            description="返回改某节点后的 top-N 最强依赖路径及逐跳证据",
            inputSchema=_impact_schema("ref", "节点 id 或 name"),
        ),
        Tool(
            name="find_table_usage",
            description="给表名反查函数、端点和前端调用方",
            inputSchema=_impact_schema("table", "数据库表名"),
        ),
        Tool(
            name="find_page_dependencies",
            description="给前端页或组件正向查端点、函数、资源和表；候选有明确标记，支持按层、kind、深度和数量裁剪",
            inputSchema=_page_dependencies_schema(),
        ),
        Tool(
            name="find_impacted_pages",
            description="改前端公共组件后反查受影响页面",
            inputSchema=_str_schema("component", "前端组件 id 或 name"),
        ),
        Tool(
            name="find_api_callers",
            description="给后端端点反查前端调用方",
            inputSchema=_impact_schema("endpoint", "后端端点 id 或 name"),
        ),
        Tool(
            name="find_node_domain",
            description="查询 endpoint 或表所属的业务域",
            inputSchema=_REF_SCHEMA,
        ),
        Tool(
            name="list_domain_members",
            description="查询业务域中的 endpoint 和表",
            inputSchema=_str_schema("domain", "业务域名"),
        ),
        Tool(
            name="find_node_community",
            description="查询节点所属结构社区及同簇成员",
            inputSchema=_REF_SCHEMA,
        ),
        Tool(
            name="list_communities",
            description="列出项目结构社区地图",
            inputSchema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "返回上限，默认 50"}
                },
            },
        ),
        Tool(
            name="search_nodes",
            description="按 name、URL、resource key 或 file 搜节点，可按 kind 过滤",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索词或 HTTP method + path"},
                    "kind": {"type": "string", "description": "可选节点 kind"},
                    "limit": {"type": "integer", "description": "返回上限，默认 50"},
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="get_resource_content",
            description="读取已建模 resource 的受限源码窗口；不接受任意路径",
            inputSchema=_resource_content_schema(),
        ),
        Tool(
            name="find_arch_role",
            description="查询文件的架构层角色",
            inputSchema=_str_schema("file", "file 路径或节点 id"),
        ),
        Tool(
            name="list_layer_members",
            description="查询某架构层角色下的文件",
            inputSchema=_str_schema("role", "架构层角色"),
        ),
        Tool(
            name="find_arch_violations",
            description="检测确定性的跨层逆向依赖",
            inputSchema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "返回上限，默认 200"}
                },
            },
        ),
        Tool(
            name="find_contract_drift",
            description="列出没有匹配后端端点的悬空前端调用",
            inputSchema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "返回上限，默认 200"}
                },
            },
        ),
        Tool(
            name="recall_code",
            description="融合 graph、CodeGraph 和向量 lane 的可解释代码召回，可限定逻辑仓",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索词"},
                    "limit": {"type": "integer", "description": "返回上限，默认 20"},
                    "repo": {
                        "type": "string",
                        "description": "可选逻辑仓标签：main、稳定 repo tag 或已登记 project id",
                    },
                    "path": {
                        "type": "string",
                        "description": "可选精确源码相对路径；提供后作为文件范围硬约束",
                    },
                },
                "required": ["query"],
            },
        ),
    ]


__all__ = ["graph_tools"]
