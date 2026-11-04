from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from oss.src.core.shared.dtos import Identifier, Lifecycle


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


class BlackboardTaskEdit(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    assignee_agent_id: Optional[UUID] = None
    status: Optional[TaskStatus] = None
    priority: Optional[TaskPriority] = None
    dependencies: Optional[List[UUID]] = None
    step_id: Optional[str] = None
    commit_hash: Optional[str] = None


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
