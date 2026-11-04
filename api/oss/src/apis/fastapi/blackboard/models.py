from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from oss.src.core.blackboard.types import (
    ApprovalStatus,
    ArtifactType,
    BlackboardArtifact,
    BlackboardTask,
    ActionApproval,
    TaskPriority,
    TaskStatus,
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


class TaskEditRequest(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    assignee_agent_id: Optional[UUID] = None
    status: Optional[TaskStatus] = None
    priority: Optional[TaskPriority] = None
    dependencies: Optional[List[UUID]] = None
    step_id: Optional[str] = None
    commit_hash: Optional[str] = None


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


class ApprovalResponse(BaseModel):
    approval: ActionApproval


class ApprovalsListResponse(BaseModel):
    count: int
    approvals: List[ActionApproval]
