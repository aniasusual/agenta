from datetime import datetime
from enum import Enum
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from oss.src.core.shared.dtos import Identifier, Lifecycle


class BlackboardValidationError(ValueError):
    """Raised when a blackboard mutation violates domain or DAG invariants."""


class BlackboardConflictError(RuntimeError):
    """Raised when a state transition conflicts with an already-settled state."""


def dedupe_uuid_list(items: Iterable[UUID]) -> List[UUID]:
    seen: set[UUID] = set()
    out: List[UUID] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out

class TaskStatus(str, Enum):
    BACKLOG = "backlog"
    IN_PROGRESS = "in_progress"
    REVIEW = "review"
    DONE = "done"
    BLOCKED = "blocked"
    CANCELED = "canceled"


class TaskPriority(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class ArtifactType(str, Enum):
    BUG_REPRODUCTION = "bug_reproduction"
    LIVE_URL = "live_url"
    LAUNCH_KIT = "launch_kit"
    RESEARCH = "research"
    GIT_MILESTONE = "git_milestone"
    GENERIC = "generic"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class BlackboardTask(Identifier, Lifecycle):
    project_id: UUID
    title: str
    description: Optional[str] = None
    assignee_agent_id: Optional[UUID] = None
    status: TaskStatus = TaskStatus.BACKLOG
    priority: TaskPriority = TaskPriority.MEDIUM
    dependencies: List[UUID] = Field(default_factory=list)
    step_id: Optional[str] = None
    commit_hash: Optional[str] = None


class BlackboardTaskCreate(BaseModel):
    title: str
    description: Optional[str] = None
    assignee_agent_id: Optional[UUID] = None
    status: TaskStatus = TaskStatus.BACKLOG
    priority: TaskPriority = TaskPriority.MEDIUM
    dependencies: List[UUID] = Field(default_factory=list)
    step_id: Optional[str] = None
    commit_hash: Optional[str] = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Task title cannot be empty.")
        return cleaned

    @field_validator("dependencies")
    @classmethod
    def _dedupe_dependencies(cls, value: List[UUID]) -> List[UUID]:
        return dedupe_uuid_list(value)


class BlackboardTaskEdit(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    assignee_agent_id: Optional[UUID] = None
    status: Optional[TaskStatus] = None
    priority: Optional[TaskPriority] = None
    dependencies: Optional[List[UUID]] = None
    step_id: Optional[str] = None
    commit_hash: Optional[str] = None

    @model_validator(mode="after")
    def _validate_explicit_fields(self) -> "BlackboardTaskEdit":
        fields = self.model_fields_set
        if "title" in fields:
            if self.title is None or not self.title.strip():
                raise ValueError("Task title cannot be null or empty.")
            self.title = self.title.strip()
        for non_nullable in ("status", "priority", "dependencies"):
            if non_nullable in fields and getattr(self, non_nullable) is None:
                raise ValueError(f"Task '{non_nullable}' cannot be null.")
        if "dependencies" in fields and self.dependencies is not None:
            self.dependencies = dedupe_uuid_list(self.dependencies)
        return self

class BlackboardArtifact(Identifier, Lifecycle):
    project_id: UUID
    task_id: Optional[UUID] = None
    agent_id: Optional[UUID] = None
    type: ArtifactType
    title: str
    data: Dict[str, Any] = Field(default_factory=dict)


class BlackboardArtifactCreate(BaseModel):
    task_id: Optional[UUID] = None
    agent_id: Optional[UUID] = None
    type: ArtifactType
    title: str
    data: Dict[str, Any] = Field(default_factory=dict)


class ActionApproval(Identifier, Lifecycle):
    project_id: UUID
    agent_id: Optional[UUID] = None
    task_id: Optional[UUID] = None
    action_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)
    status: ApprovalStatus = ApprovalStatus.PENDING
    founder_notes: Optional[str] = None
    resolved_at: Optional[datetime] = None


class ActionApprovalCreate(BaseModel):
    agent_id: Optional[UUID] = None
    task_id: Optional[UUID] = None
    action_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)


class ActionApprovalResolve(BaseModel):
    status: ApprovalStatus
    founder_notes: Optional[str] = None

    @field_validator("status")
    @classmethod
    def _reject_pending_resolution(cls, value: ApprovalStatus) -> ApprovalStatus:
        if value == ApprovalStatus.PENDING:
            raise ValueError("Approval resolution status must be 'approved' or 'rejected'.")
        return value


def validate_and_resolve_task_create(
    *,
    task_create: BlackboardTaskCreate,
    existing_tasks: Mapping[UUID, Tuple[TaskStatus, List[UUID]]],
) -> Tuple[TaskStatus, List[UUID]]:
    """Validate prerequisite existence and compute initial task status."""
    deps = dedupe_uuid_list(task_create.dependencies)
    for dep_id in deps:
        if dep_id not in existing_tasks:
            raise BlackboardValidationError(
                f"Dependency task {dep_id} does not exist in this project."
            )

    effective_status = task_create.status
    if deps:
        all_done = all(existing_tasks[d][0] == TaskStatus.DONE for d in deps)
        if not all_done and effective_status in (
            TaskStatus.BACKLOG,
            TaskStatus.IN_PROGRESS,
        ):
            effective_status = TaskStatus.BLOCKED

    return effective_status, deps


def validate_and_resolve_task_edit(
    *,
    task_id: UUID,
    task_edit: BlackboardTaskEdit,
    existing_tasks: Mapping[UUID, Tuple[TaskStatus, List[UUID]]],
) -> Tuple[TaskStatus, List[UUID]]:
    """Validate DAG integrity (existence, no self-loop, no cycle) and re-evaluate status."""
    current_status, current_deps = existing_tasks[task_id]
    fields = task_edit.model_fields_set
    deps_edited = "dependencies" in fields
    status_edited = "status" in fields

    next_deps = (
        dedupe_uuid_list(task_edit.dependencies)
        if deps_edited and task_edit.dependencies is not None
        else list(current_deps)
    )

    if deps_edited:
        if task_id in next_deps:
            raise BlackboardValidationError(f"Task {task_id} cannot depend on itself.")
        for dep_id in next_deps:
            if dep_id not in existing_tasks:
                raise BlackboardValidationError(
                    f"Dependency task {dep_id} does not exist in this project."
                )
        # Detect any cycle reachable from `next_deps` back to `task_id`
        visited: set[UUID] = set()
        stack: List[UUID] = list(next_deps)
        while stack:
            curr = stack.pop()
            if curr == task_id:
                raise BlackboardValidationError(
                    f"Circular task dependency detected involving task {task_id}."
                )
            if curr in visited:
                continue
            visited.add(curr)
            _, curr_deps = existing_tasks.get(curr, (TaskStatus.BACKLOG, []))
            stack.extend(curr_deps)

    all_deps_done = all(
        existing_tasks[d][0] == TaskStatus.DONE
        for d in next_deps
        if d in existing_tasks
    )

    if status_edited and task_edit.status is not None:
        effective_status = task_edit.status
        if (
            next_deps
            and not all_deps_done
            and effective_status == TaskStatus.BACKLOG
        ):
            effective_status = TaskStatus.BLOCKED
    elif deps_edited:
        if next_deps and not all_deps_done:
            effective_status = (
                TaskStatus.BLOCKED
                if current_status in (TaskStatus.BACKLOG, TaskStatus.IN_PROGRESS)
                else current_status
            )
        else:
            effective_status = (
                TaskStatus.BACKLOG
                if current_status == TaskStatus.BLOCKED
                else current_status
            )
    else:
        effective_status = current_status

    return effective_status, next_deps
