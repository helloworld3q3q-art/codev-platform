"""PostgreSQL 无版本遗留 schema 桥接选择与执行测试。"""

from __future__ import annotations

import pytest

from codev_platform.web.db.migration_contract import (
    DatabaseMigrationError,
    SchemaFingerprint,
)
from codev_platform.web.db.migration_legacy_postgres import (
    POSTGRES_LEGACY_SCHEMA_BRIDGES,
    PostgresLegacySchemaBridge,
    reconcile_postgres_legacy_schema,
)


def _fingerprint(marker: str) -> SchemaFingerprint:
    return SchemaFingerprint(marker * 64, 19)


def test_queue_v1_bridge_declares_exact_inverse_and_target() -> None:
    bridge = POSTGRES_LEGACY_SCHEMA_BRIDGES[0]

    assert bridge.target_revision == "0009_agent_memory"
    assert bridge.name == "agent-memory-with-queue-v1"
    assert bridge.reference_sql[0].count("DROP COLUMN") == 18
    assert bridge.upgrade_sql[0].count("ADD COLUMN") == 18
    for column in ("pending_token", "active_heartbeat_at", "quarantine_at"):
        assert column in bridge.reference_sql[0]
        assert column in bridge.upgrade_sql[0]


def test_exact_legacy_source_executes_only_selected_bridge() -> None:
    bridge = POSTGRES_LEGACY_SCHEMA_BRIDGES[0]
    source = _fingerprint("1")
    expected = _fingerprint("2")
    statements: list[str] = []

    revision = reconcile_postgres_legacy_schema(
        source,
        {bridge.target_revision: expected},
        build_source_fingerprint=lambda selected: source if selected is bridge else expected,
        execute=lambda statement: statements.append(statement),
    )

    assert revision == bridge.target_revision
    assert statements == list(bridge.upgrade_sql)


def test_unknown_legacy_source_is_not_mutated() -> None:
    bridge = POSTGRES_LEGACY_SCHEMA_BRIDGES[0]
    statements: list[str] = []

    revision = reconcile_postgres_legacy_schema(
        _fingerprint("f"),
        {bridge.target_revision: _fingerprint("2")},
        build_source_fingerprint=lambda _selected: _fingerprint("1"),
        execute=lambda statement: statements.append(statement),
    )

    assert revision is None
    assert statements == []


def test_ambiguous_legacy_source_fails_before_mutation() -> None:
    source = _fingerprint("1")
    bridges = (
        PostgresLegacySchemaBridge("first", "0001_base", ("SELECT 1",), ("SELECT 2",)),
        PostgresLegacySchemaBridge("second", "0002_head", ("SELECT 1",), ("SELECT 3",)),
    )
    statements: list[str] = []

    with pytest.raises(DatabaseMigrationError, match="不唯一"):
        reconcile_postgres_legacy_schema(
            source,
            {"0001_base": _fingerprint("2"), "0002_head": _fingerprint("3")},
            build_source_fingerprint=lambda _selected: source,
            execute=lambda statement: statements.append(statement),
            bridges=bridges,
        )

    assert statements == []
