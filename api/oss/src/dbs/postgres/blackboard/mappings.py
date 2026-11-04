from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from oss.src.core.blackboard.types import (
    ActionApproval,
    ActionApprovalCreate,
    ActionApprovalResolve,
    ApprovalStatus,
    ArtifactType,
    BlackboardArtifact,
    BlackboardArtifactCreate,
    BlackboardTask,
    BlackboardTaskCreate,
    BlackboardTaskEdit,
    TaskPriority,
    TaskStatus,
)
from oss.src.dbs.postgres.blackboard.dbes import (
    ActionApprovalDBE,
    BlackboardArtifactDBE,
    BlackboardTaskDBE,
)


def task_dbe_from_create(
    *,
    project_id: UUID,
    dto: BlackboardTaskCreate,
) -> BlackboardTaskDBE:
    return BlackboardTaskDBE(
        project_id=project_id,
        title=dto.title,
        description=dto.description,
        assignee_agent_id=dto.assignee_agent_id,
        status=dto.status.value if isinstance(dto.status, TaskStatus) else dto.status,
        priority=dto.priority.value if isinstance(dto.priority, TaskPriority) else dto.priority,
        dependencies=[str(d) for d in dto.dependencies],
        step_id=dto.step_id,
        commit_hash=dto.commit_hash,
    )


def task_dbe_apply_edit(
    *,
    dbe: BlackboardTaskDBE,
    dto: BlackboardTaskEdit,
) -> BlackboardTaskDBE:
    if dto.title is not None:
        dbe.title = dto.title
    if dto.description is not None:
        dbe.description = dto.description
    if dto.assignee_agent_id is not None:
        dbe.assignee_agent_id = dto.assignee_agent_id
    if dto.status is not None:
        dbe.status = dto.status.value if isinstance(dto.status, TaskStatus) else dto.status
    if dto.priority is not None:
        dbe.priority = dto.priority.value if isinstance(dto.priority, TaskPriority) else dto.priority
    if dto.dependencies is not None:
        dbe.dependencies = [str(d) for d in dto.dependencies]
    if dto.step_id is not None:
        dbe.step_id = dto.step_id
    if dto.commit_hash is not None:
        dbe.commit_hash = dto.commit_hash
    dbe.updated_at = datetime.now(timezone.utc)
    return dbe


def task_dto_from_dbe(dbe: BlackboardTaskDBE) -> BlackboardTask:
    deps = []
    if isinstance(dbe.dependencies, list):
        for d in dbe.dependencies:
            try:
                deps.append(UUID(str(d)))
            except (ValueError, TypeError):
                continue

    return BlackboardTask(
        id=dbe.id,
        project_id=dbe.project_id,
        title=dbe.title,
        description=dbe.description,
        assignee_agent_id=dbe.assignee_agent_id,
        status=TaskStatus(dbe.status) if dbe.status in TaskStatus._value2member_map_ else TaskStatus.BACKLOG,
        priority=TaskPriority(dbe.priority) if dbe.priority in TaskPriority._value2member_map_ else TaskPriority.MEDIUM,
        dependencies=deps,
        step_id=dbe.step_id,
        commit_hash=dbe.commit_hash,
        created_at=dbe.created_at,
        updated_at=dbe.updated_at,
        deleted_at=dbe.deleted_at,
        created_by_id=dbe.created_by_id,
        updated_by_id=dbe.updated_by_id,
        deleted_by_id=dbe.deleted_by_id,
    )


def artifact_dbe_from_create(
    *,
    project_id: UUID,
    dto: BlackboardArtifactCreate,
) -> BlackboardArtifactDBE:
    return BlackboardArtifactDBE(
        project_id=project_id,
        task_id=dto.task_id,
        agent_id=dto.agent_id,
        type=dto.type.value if isinstance(dto.type, ArtifactType) else dto.type,
        title=dto.title,
        data=dto.data,
    )


def artifact_dto_from_dbe(dbe: BlackboardArtifactDBE) -> BlackboardArtifact:
    return BlackboardArtifact(
        id=dbe.id,
        project_id=dbe.project_id,
        task_id=dbe.task_id,
        agent_id=dbe.agent_id,
        type=ArtifactType(dbe.type) if dbe.type in ArtifactType._value2member_map_ else ArtifactType.GENERIC,
        title=dbe.title,
        data=dbe.data or {},
        created_at=dbe.created_at,
        updated_at=dbe.updated_at,
        deleted_at=dbe.deleted_at,
        created_by_id=dbe.created_by_id,
        updated_by_id=dbe.updated_by_id,
        deleted_by_id=dbe.deleted_by_id,
    )


def approval_dbe_from_create(
    *,
    project_id: UUID,
    dto: ActionApprovalCreate,
) -> ActionApprovalDBE:
    return ActionApprovalDBE(
        project_id=project_id,
        agent_id=dto.agent_id,
        task_id=dto.task_id,
        action_type=dto.action_type,
        payload=dto.payload,
        status=ApprovalStatus.PENDING.value,
    )


def approval_dbe_apply_resolve(
    *,
    dbe: ActionApprovalDBE,
    dto: ActionApprovalResolve,
) -> ActionApprovalDBE:
    dbe.status = dto.status.value if isinstance(dto.status, ApprovalStatus) else dto.status
    if dto.founder_notes is not None:
        dbe.founder_notes = dto.founder_notes
    dbe.resolved_at = datetime.now(timezone.utc)
    dbe.updated_at = datetime.now(timezone.utc)
    return dbe


def approval_dto_from_dbe(dbe: ActionApprovalDBE) -> ActionApproval:
    return ActionApproval(
        id=dbe.id,
        project_id=dbe.project_id,
        agent_id=dbe.agent_id,
        task_id=dbe.task_id,
        action_type=dbe.action_type,
        payload=dbe.payload or {},
        status=ApprovalStatus(dbe.status) if dbe.status in ApprovalStatus._value2member_map_ else ApprovalStatus.PENDING,
        founder_notes=dbe.founder_notes,
        resolved_at=dbe.resolved_at,
        created_at=dbe.created_at,
        updated_at=dbe.updated_at,
        deleted_at=dbe.deleted_at,
        created_by_id=dbe.created_by_id,
        updated_by_id=dbe.updated_by_id,
        deleted_by_id=dbe.deleted_by_id,
    )
