"""add blackboard tables for autonomous multi-agent company workspace

Revision ID: oss000000075
Revises: oss000000074
Create Date: 2026-11-04 00:00:00.000000

- blackboard_tasks: Kanban task ledger with dependencies, assignees, and git milestone checkpoints
- blackboard_artifacts: Structured outputs (live_url, bug_reproduction, launch_kit) produced by agents
- blackboard_approvals: High-stakes founder action inbox queue for 1-click approvals
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "oss000000075"
down_revision: Union[str, None] = "oss000000074"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. blackboard_tasks
    op.create_table(
        "blackboard_tasks",
        sa.Column("project_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("assignee_agent_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="backlog", nullable=False),
        sa.Column("priority", sa.String(length=32), server_default="medium", nullable=False),
        sa.Column(
            "dependencies",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        sa.Column("step_id", sa.String(length=64), nullable=True),
        sa.Column("commit_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.current_timestamp(),
            nullable=True,
        ),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("deleted_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "id"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_tasks_project_id_status",
        "blackboard_tasks",
        ["project_id", "status"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_tasks_project_id_assignee",
        "blackboard_tasks",
        ["project_id", "assignee_agent_id"],
        postgresql_where=sa.text("assignee_agent_id IS NOT NULL"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_tasks_project_id_created_at",
        "blackboard_tasks",
        ["project_id", "created_at"],
        if_not_exists=True,
    )

    # 2. blackboard_artifacts
    op.create_table(
        "blackboard_artifacts",
        sa.Column("project_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("task_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("agent_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.current_timestamp(),
            nullable=True,
        ),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("deleted_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "id"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_artifacts_project_id_task_id",
        "blackboard_artifacts",
        ["project_id", "task_id"],
        postgresql_where=sa.text("task_id IS NOT NULL"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_artifacts_project_id_type",
        "blackboard_artifacts",
        ["project_id", "type"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_artifacts_project_id_created_at",
        "blackboard_artifacts",
        ["project_id", "created_at"],
        if_not_exists=True,
    )

    # 3. blackboard_approvals
    op.create_table(
        "blackboard_approvals",
        sa.Column("project_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("task_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("founder_notes", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.current_timestamp(),
            nullable=True,
        ),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("deleted_by_id", sa.UUID(as_uuid=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "id"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_approvals_project_id_status",
        "blackboard_approvals",
        ["project_id", "status"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_approvals_project_id_task_id",
        "blackboard_approvals",
        ["project_id", "task_id"],
        postgresql_where=sa.text("task_id IS NOT NULL"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_blackboard_approvals_project_id_created_at",
        "blackboard_approvals",
        ["project_id", "created_at"],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("blackboard_approvals")
    op.drop_table("blackboard_artifacts")
    op.drop_table("blackboard_tasks")
