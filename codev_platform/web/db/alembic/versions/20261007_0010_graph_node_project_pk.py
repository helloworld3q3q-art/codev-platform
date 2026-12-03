"""Include project_id in the graph_nodes primary key.

Revision ID: 0010_graph_node_project_pk
Revises: 0009_agent_memory
"""
from __future__ import annotations

from alembic import op


revision: str = "0010_graph_node_project_pk"
down_revision: str | None = "0009_agent_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("graph_nodes_pkey", "graph_nodes", type_="primary")
    op.create_primary_key(
        "graph_nodes_pkey",
        "graph_nodes",
        ["project_id", "id", "plugin"],
    )


def downgrade() -> None:
    # The old key cannot represent duplicate (id, plugin) values across projects.
    # Refuse a lossy downgrade instead of deleting an arbitrary project's row.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM graph_nodes
                GROUP BY id, plugin
                HAVING COUNT(*) > 1
            ) THEN
                RAISE EXCEPTION
                    'cannot downgrade graph_nodes PK: cross-project node IDs overlap';
            END IF;
        END $$
        """
    )
    op.drop_constraint("graph_nodes_pkey", "graph_nodes", type_="primary")
    op.create_primary_key("graph_nodes_pkey", "graph_nodes", ["id", "plugin"])
