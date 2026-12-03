"""PostgreSQL 无版本遗留 schema 的显式、可插拔桥接声明。"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from codev_platform.web.db.migration_contract import (
    DatabaseMigrationError,
    SchemaFingerprint,
)


_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_REVISION = re.compile(r"[a-z0-9_]{1,64}\Z")


@dataclass(frozen=True, slots=True)
class PostgresLegacySchemaBridge:
    """一个严格源形态到既有 Alembic revision 的事务内桥接。"""

    name: str
    target_revision: str
    reference_sql: tuple[str, ...]
    upgrade_sql: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.name) is not str or _NAME.fullmatch(self.name) is None:
            raise DatabaseMigrationError("遗留 schema 桥接名称无效")
        if (
            type(self.target_revision) is not str
            or _REVISION.fullmatch(self.target_revision) is None
        ):
            raise DatabaseMigrationError("遗留 schema 桥接 revision 无效")
        for statements in (self.reference_sql, self.upgrade_sql):
            if (
                type(statements) is not tuple
                or not statements
                or any(type(statement) is not str or not statement.strip() for statement in statements)
            ):
                raise DatabaseMigrationError("遗留 schema 桥接 SQL 无效")


_QUEUE_V2_COLUMNS = (
    ("pending_token", "TEXT"),
    ("pending_enqueued_at", "DOUBLE PRECISION"),
    ("pending_updated_at", "DOUBLE PRECISION"),
    ("pending_meta_json", "TEXT"),
    ("active_enqueued_at", "DOUBLE PRECISION"),
    ("active_meta_json", "TEXT"),
    ("active_heartbeat_at", "DOUBLE PRECISION"),
    ("result_status", "TEXT"),
    ("result_finished_at", "DOUBLE PRECISION"),
    ("result_enqueued_at", "DOUBLE PRECISION"),
    ("result_meta_json", "TEXT"),
    ("quarantine_reason", "TEXT"),
    ("quarantine_attempt_id", "TEXT"),
    ("quarantine_fence", "TEXT"),
    ("quarantine_process_identity", "TEXT"),
    ("quarantine_containment_kind", "TEXT"),
    ("quarantine_native_ref", "TEXT"),
    ("quarantine_at", "DOUBLE PRECISION"),
)


def _alter_queue(action: str) -> str:
    if action == "add":
        clauses = ",\n    ".join(
            f"ADD COLUMN {name} {data_type}" for name, data_type in _QUEUE_V2_COLUMNS
        )
    elif action == "drop":
        clauses = ",\n    ".join(
            f"DROP COLUMN {name}" for name, _data_type in reversed(_QUEUE_V2_COLUMNS)
        )
    else:  # pragma: no cover - import-time fixed callers only.
        raise DatabaseMigrationError("遗留 schema 桥接动作无效")
    return f"ALTER TABLE reindex_jobs\n    {clauses}"


POSTGRES_LEGACY_SCHEMA_BRIDGES = (
    PostgresLegacySchemaBridge(
        name="agent-memory-with-queue-v1",
        target_revision="0009_agent_memory",
        reference_sql=(_alter_queue("drop"),),
        upgrade_sql=(_alter_queue("add"),),
    ),
)


def reconcile_postgres_legacy_schema(
    target: SchemaFingerprint,
    references: Mapping[str, SchemaFingerprint],
    *,
    build_source_fingerprint: Callable[[PostgresLegacySchemaBridge], SchemaFingerprint],
    execute: Callable[[str], object],
    bridges: tuple[PostgresLegacySchemaBridge, ...] = POSTGRES_LEGACY_SCHEMA_BRIDGES,
) -> str | None:
    """精确匹配一个桥接源形态后执行声明式 DDL，未知或歧义形态失败关闭。"""
    if type(target) is not SchemaFingerprint or not isinstance(references, Mapping):
        raise DatabaseMigrationError("遗留 schema 桥接输入无效")
    if (
        type(bridges) is not tuple
        or not bridges
        or any(type(bridge) is not PostgresLegacySchemaBridge for bridge in bridges)
        or not callable(build_source_fingerprint)
        or not callable(execute)
    ):
        raise DatabaseMigrationError("遗留 schema 桥接配置无效")

    matches: list[PostgresLegacySchemaBridge] = []
    for bridge in bridges:
        expected = references.get(bridge.target_revision)
        if type(expected) is not SchemaFingerprint:
            raise DatabaseMigrationError("遗留 schema 桥接目标不可用")
        source = build_source_fingerprint(bridge)
        if type(source) is not SchemaFingerprint:
            raise DatabaseMigrationError("遗留 schema 桥接源指纹无效")
        if source == target:
            matches.append(bridge)
    if not matches:
        return None
    if len(matches) != 1:
        raise DatabaseMigrationError("遗留 schema 桥接源形态不唯一")

    selected = matches[0]
    for statement in selected.upgrade_sql:
        execute(statement)
    return selected.target_revision


__all__ = [
    "POSTGRES_LEGACY_SCHEMA_BRIDGES",
    "PostgresLegacySchemaBridge",
    "reconcile_postgres_legacy_schema",
]
