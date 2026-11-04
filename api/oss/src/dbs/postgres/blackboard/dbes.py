from sqlalchemy import (
    Column,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    TIMESTAMP,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from oss.src.dbs.postgres.shared.base import Base
from oss.src.dbs.postgres.shared.dbas import (
    IdentifierDBA,
    LifecycleDBA,
    ProjectScopeDBA,
)


class BlackboardTaskDBE(
    Base,
    ProjectScopeDBA,
    IdentifierDBA,
    LifecycleDBA,
):
    __tablename__ = "blackboard_tasks"

    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    assignee_agent_id = Column(UUID(as_uuid=True), nullable=True)
    status = Column(String(32), nullable=False, default="backlog")
    priority = Column(String(32), nullable=False, default="medium")
    dependencies = Column(JSONB, nullable=False, default=list)
    step_id = Column(String(64), nullable=True)
    commit_hash = Column(String(64), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            ondelete="CASCADE",
        ),
        PrimaryKeyConstraint("project_id", "id"),
        Index(
            "ix_blackboard_tasks_project_id_status",
            "project_id",
            "status",
        ),
        Index(
            "ix_blackboard_tasks_project_id_assignee",
            "project_id",
            "assignee_agent_id",
            postgresql_where=text("assignee_agent_id IS NOT NULL"),
        ),
        Index(
            "ix_blackboard_tasks_project_id_created_at",
            "project_id",
            "created_at",
        ),
    )


class BlackboardArtifactDBE(
    Base,
    ProjectScopeDBA,
    IdentifierDBA,
    LifecycleDBA,
):
    __tablename__ = "blackboard_artifacts"

    task_id = Column(UUID(as_uuid=True), nullable=True)
    agent_id = Column(UUID(as_uuid=True), nullable=True)
    type = Column(String(64), nullable=False)
    title = Column(String(255), nullable=False)
    data = Column(JSONB, nullable=False, default=dict)

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            ondelete="CASCADE",
        ),
        PrimaryKeyConstraint("project_id", "id"),
        Index(
            "ix_blackboard_artifacts_project_id_task_id",
            "project_id",
            "task_id",
            postgresql_where=text("task_id IS NOT NULL"),
        ),
        Index(
            "ix_blackboard_artifacts_project_id_type",
            "project_id",
            "type",
        ),
        Index(
            "ix_blackboard_artifacts_project_id_created_at",
            "project_id",
            "created_at",
        ),
    )


class ActionApprovalDBE(
    Base,
    ProjectScopeDBA,
    IdentifierDBA,
    LifecycleDBA,
):
    __tablename__ = "blackboard_approvals"

    agent_id = Column(UUID(as_uuid=True), nullable=True)
    task_id = Column(UUID(as_uuid=True), nullable=True)
    action_type = Column(String(64), nullable=False)
    payload = Column(JSONB, nullable=False, default=dict)
    status = Column(String(32), nullable=False, default="pending")
    founder_notes = Column(Text, nullable=True)
    resolved_at = Column(TIMESTAMP(timezone=True), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            ondelete="CASCADE",
        ),
        PrimaryKeyConstraint("project_id", "id"),
        Index(
            "ix_blackboard_approvals_project_id_status",
            "project_id",
            "status",
        ),
        Index(
            "ix_blackboard_approvals_project_id_task_id",
            "project_id",
            "task_id",
            postgresql_where=text("task_id IS NOT NULL"),
        ),
        Index(
            "ix_blackboard_approvals_project_id_created_at",
            "project_id",
            "created_at",
        ),
    )
