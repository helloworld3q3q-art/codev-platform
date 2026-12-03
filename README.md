<div align="center">

# codev-platform

**Give your AI coding assistants full-stack, cross-repo code intelligence & layered memory via MCP.**

**通过 MCP 为 AI 编程助手提供全栈跨仓代码图谱、混合文档检索、跨层影响分析与分层团队记忆。**

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-Streamable_HTTP_%26_SSE-8A2BE2.svg)](#4-mcp-services--四套-mcp-服务)
[![Status](https://img.shields.io/badge/Status-Pre--release-orange.svg)](#quick-start--3-分钟快速上手)

[English](#-why-codev-platform) · [简体中文](#-为什么需要-codev-platform) · [Quick Start](#-quick-start--3-分钟快速上手) · [Architecture](#-architecture--系统架构) · [MCP Services](#-4-mcp-services--四套-mcp-服务)

</div>

---

## Why `codev-platform`?

Modern AI coding assistants (Claude Code, Codex, OpenCode, Antigravity, Cursor, etc.) are great inside a single file, but struggle on real-world multi-repo engineering teams:

| Pain Point in Real Projects | Bare AI Coding Assistant | With `codev-platform` |
| --- | --- | --- |
| **Cross-repo / full-stack blind spots** | Greps one repo at a time; misses how a frontend view calls a backend API and touches a DB table | **Unified Graph + Impact Analysis** traces `Frontend Page → API Endpoint → Service/Function → DB Table` across multiple repos (`extra_repos`) |
| **Noisy keyword search on docs & rules** | Misses architecture docs, postmortems, and conventions unless exact filenames are guessed | **Hybrid RAG (`platform-docs`)** combines vector embeddings + BM25 + RRF + Reranker, isolated per `project_id` |
| **Symbol & call-graph hallucinations** | Reads hundreds of lines or guesses callers/callees | **Multi-tenant CodeGraph (`codegraph`)** resolves exact definitions, references, and call chains |
| **Zero team / cross-session memory** | Repeats the same mistakes across sessions and teammates | **Layered Agent Memory (`agent-memory`)** scoped by Organization → Team → Project → Personal, with conflict resolution |
| **Multi-project contamination** | Context leaks between repositories | Strict **`project_id` isolation** across indexes, graphs, collections, and token ACLs |

## 为什么需要 `codev-platform`？

当项目演进到**前后端分仓、多微服务、多人协作**时，单靠 AI 助手自带的本地 grep 往往会“只见树木不见森林”：

- **跨层影响看不全**：改一个后端接口或数据库表，AI 很难准确回答“会影响哪些前端页面和上游调用方”。
- **文档与规范召回弱**：架构文档、事故复盘、工程规范分散在各处，AI 经常靠猜。
- **团队经验无法沉淀**：踩过的坑换个会话或换位同事就重踩一遍。

`codev-platform` 把这些能力收敛为一套**可本地运行、也可团队共享的 MCP 基础设施**，支持通过标准 MCP 协议直接接入 **Claude Code、Codex、OpenCode、Antigravity** 等客户端，并自带 **React 管理控制台 (`web-ui`)** 与 **可插拔多模型 Agent 服务**。

---

## Architecture / 系统架构

```mermaid
flowchart TB
    subgraph Clients["AI Clients & Console / AI 客户端与控制台"]
        C1["Claude Code / Codex"]
        C2["OpenCode / Antigravity"]
        C3["Web UI (React Console)"]
    end

    subgraph MCP["4 MCP Services (Streamable HTTP & SSE) / 四套 MCP 服务"]
        M1["platform-docs (:18083)<br/>Hybrid RAG + Reranker"]
        M2["codegraph (:18091)<br/>Multi-tenant Symbol & Call Graph"]
        M3["graph (:18092)<br/>Unified Cross-Layer Impact Graph"]
        M4["agent-memory (:18087)<br/>Layered Org / Project / Personal Memory"]
    end

    subgraph Storage["Per-Project Isolated Storage (project_id) / 按 project_id 隔离存储"]
        S1[("ChromaDB + BM25<br/>Docs & Code Vectors")]
        S2[("CodeGraph SQLite<br/>AST / Symbol Index")]
        S3[("Unified Graph Store<br/>SQLite / PostgreSQL")]
        S4[("Memory & Reindex Queue<br/>Local / PostgreSQL")]
    end

    C1 & C2 & C3 --> M1 & M2 & M3 & M4
    M1 --> S1
    M2 --> S2
    M3 --> S3
    M4 --> S4
```

---

## 4 MCP Services / 四套 MCP 服务

| Service / 服务 | Default Port | Core Tools / 核心能力 |
| --- | --- | --- |
| **`platform-docs`** | `18083` | `search_docs` — Hybrid vector + BM25 + RRF + Reranker document retrieval per `project_id` |
| **`codegraph`** | `18091` | Multi-tenant proxy for symbol lookup, callers/callees, and call-chain exploration |
| **`graph`** | `18092` | `impact_analysis`, `find_table_usage`, `search_nodes` — Cross-layer lineage across frontend, APIs, functions, and DB tables |
| **`agent-memory`** | `18087` | Layered memory recall & write (`org` / `team` / `project` / `personal`) with redline priority |

> All 4 services support **Bearer Token Auth + Project ACLs**, **dual-instance switching** (`local` working tree vs shared `platform` baseline), and **Git hook / Webhook incremental reindexing**.

---

## Quick Start / 3 分钟快速上手

> **Prerequisites**: Python 3.10+ (CPU-only works out of the box for the built-in `demo` project; GPU is optional for local Qwen3 embedding/reranker models).

### 1. Install / 安装

```bash
git clone https://github.com/helloworld3q3q-art/codev-platform.git
cd codev-platform

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install -e ".[dev]"

codev-platform --help
```

### 2. Try the Built-in `demo` Project (No GPU Required) / 零 GPU 体验内置 Demo

The repository includes a self-contained fictional e-commerce project (`demo/`, **AcmeShop**) so you can test indexing and retrieval immediately without connecting any private repository:

```bash
# 1) Index demo docs into Chroma (defaults to CPU)
python demo/index_demo.py --force

# 2) Start local MCP services
codev-platform serve-mcp start
codev-platform serve-mcp status
```

Then connect your MCP client (e.g., Claude Code, Codex, OpenCode, or Antigravity) to:

```json
{
  "mcpServers": {
    "platform-docs": { "url": "http://127.0.0.1:18083/mcp?project_id=demo" },
    "codegraph":     { "url": "http://127.0.0.1:18091/mcp?project_id=demo" },
    "agent-memory":  { "url": "http://127.0.0.1:18087/mcp?project_id=demo" },
    "graph":         { "url": "http://127.0.0.1:18092/mcp?project_id=demo" }
  }
}
```

Try asking your AI assistant:
- *"Why did inventory oversell in AcmeShop?"* (`库存为什么会超卖`)
- *"What are the order status enums?"* (`订单状态有哪些枚举`)

See [`demo/README.md`](demo/README.md) for full demo details.

### 3. Onboard Your Own Repository / 接入你自己的业务仓库

```bash
# Inspect environment & generate ~/.codev-platform/config.json
codev-platform setup --dry-run
codev-platform setup --auto

# Onboard a repository (registers project_id & local config)
codev-platform onboard my-app --repo /path/to/my-app --no-index

# Verify config (redacts all secrets)
codev-platform config doctor --redact
```

> Never commit real API keys, tokens, or machine-local configs. See [`config.example.json`](config.example.json) for all supported fields (including pluggable OpenAI-compatible & Anthropic LLM providers).

---

## Repository Layout / 仓库结构

| Path / 路径 | Description / 说明 |
| --- | --- |
| [`codev_platform/`](codev_platform/) | Core Python package: CLI, 4 MCP servers, Chroma RAG, CodeGraph proxy, Unified Graph & Impact engine, pluggable Agent, Web API, Gateway Auth/ACL, and Reindex Worker |
| [`web-ui/`](web-ui/) | React 18 + UmiJS Max + Ant Design Pro administration console |
| [`demo/`](demo/) | Self-contained AcmeShop demo project for instant local testing |
| [`platform_meta/`](platform_meta/) | Project registry metadata |
| [`docs/`](docs/) | Setup, usage, architecture, and onboarding documentation |
| [`eval/`](eval/) | Evaluation harness for retrieval, recall, planner, and agent E2E quality |
| [`tests/`](tests/) | Automated test suite |

---

## Common Commands / 常用命令

```bash
codev-platform --help                       # List all CLI commands
codev-platform init <project-id>            # Initialize project_id in current repo
codev-platform serve-mcp status             # Check all 4 MCP services
codev-platform health --all                 # Run platform health diagnostics
codev-platform config doctor --redact       # Validate config safely

# Run release-gate tests & lint
python -m pytest tests/test_cli_parser.py tests/test_sync_hooks.py tests/test_resources_packaging.py
python -m ruff check codev_platform
```

---

## Contributing & Security / 参与贡献与安全

- **Contributing**: Issues, PRs, and language/framework scanner plugins are welcome! See [`CONTRIBUTING.md`](CONTRIBUTING.md).
- **Security**: Please follow [`SECURITY.md`](SECURITY.md) for responsible disclosure. Do not post secrets or vulnerabilities in public issues.
- **Status**: Pre-release — validate in an isolated development environment before deploying for production teams.

## License / 开源许可

Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for attribution details.
