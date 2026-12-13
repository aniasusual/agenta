from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from oss.src.core.blackboard.types import (
    ActionApproval,
    ApprovalStatus,
    ArtifactType,
    BlackboardArtifact,
    BlackboardTask,
    TaskPriority,
    TaskStatus,
    dedupe_uuid_list,
)


# --- TASKS ----------------------------------------------------------------- #


class TaskCreateRequest(BaseModel):
    title: str = Field(..., description="Short summary of work item")
    description: Optional[str] = Field(None, description="Detailed instructions / scope")
    assignee_agent_id: Optional[UUID] = Field(None, description="UUID of assigned agent")
    status: TaskStatus = Field(default=TaskStatus.BACKLOG, description="Initial state")
    priority: TaskPriority = Field(default=TaskPriority.MEDIUM, description="Task priority")
    dependencies: List[UUID] = Field(default_factory=list, description="IDs of prerequisite tasks")
    step_id: Optional[str] = Field(None, description="Optional step checkpoint identifier")
    commit_hash: Optional[str] = Field(None, description="Optional Git commit hash")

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


class TaskEditRequest(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    assignee_agent_id: Optional[UUID] = None
    status: Optional[TaskStatus] = None
    priority: Optional[TaskPriority] = None
    dependencies: Optional[List[UUID]] = None
    step_id: Optional[str] = None
    commit_hash: Optional[str] = None

    @model_validator(mode="after")
    def _validate_explicit_fields(self) -> "TaskEditRequest":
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

class TaskResponse(BaseModel):
    task: BlackboardTask


class TasksListResponse(BaseModel):
    count: int
    tasks: List[BlackboardTask]


# --- ARTIFACTS ------------------------------------------------------------- #


class ArtifactCreateRequest(BaseModel):
    task_id: Optional[UUID] = Field(None, description="Associated task ID")
    agent_id: Optional[UUID] = Field(None, description="Agent that produced the artifact")
    type: ArtifactType = Field(..., description="Type of artifact")
    title: str = Field(..., description="Short descriptive title")
    data: Dict[str, Any] = Field(default_factory=dict, description="Structured artifact payload")


class ArtifactResponse(BaseModel):
    artifact: BlackboardArtifact


class ArtifactsListResponse(BaseModel):
    count: int
    artifacts: List[BlackboardArtifact]


# --- APPROVALS ------------------------------------------------------------- #


class ApprovalCreateRequest(BaseModel):
    agent_id: Optional[UUID] = Field(None, description="Agent requesting approval")
    task_id: Optional[UUID] = Field(None, description="Associated task ID")
    action_type: str = Field(..., description="High-stakes action identifier")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Action details payload")


class ApprovalResolveRequest(BaseModel):
    status: ApprovalStatus = Field(..., description="approved or rejected")
    founder_notes: Optional[str] = Field(None, description="Optional founder comment or instructions")

    @field_validator("status")
    @classmethod
    def _reject_pending_resolution(cls, value: ApprovalStatus) -> ApprovalStatus:
        if value == ApprovalStatus.PENDING:
            raise ValueError("Approval resolution status must be 'approved' or 'rejected'.")
        return value

class ApprovalResponse(BaseModel):
    approval: ActionApproval


class ApprovalsListResponse(BaseModel):
    count: int
    approvals: List[ActionApproval]
