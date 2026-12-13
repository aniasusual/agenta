from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple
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
    TaskStatus,
)


class BlackboardDAOInterface(ABC):
    @abstractmethod
    async def create_task(
        self,
        *,
        project_id: UUID,
        task_create: BlackboardTaskCreate,
    ) -> BlackboardTask:
        pass

    @abstractmethod
    async def get_task(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
    ) -> Optional[BlackboardTask]:
        pass

    @abstractmethod
    async def update_task(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        task_edit: BlackboardTaskEdit,
    ) -> Optional[BlackboardTask]:
        pass

    @abstractmethod
    async def update_task_and_unblock_dependents(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        task_edit: BlackboardTaskEdit,
    ) -> Tuple[Optional[BlackboardTask], List[BlackboardTask]]:
        pass

    @abstractmethod
    async def list_tasks(
        self,
        *,
        project_id: UUID,
        status: Optional[TaskStatus] = None,
        assignee_agent_id: Optional[UUID] = None,
    ) -> List[BlackboardTask]:
        pass

    @abstractmethod
    async def count_tasks_by_status(
        self,
        *,
        project_id: UUID,
    ) -> Dict[TaskStatus, int]:
        pass
    @abstractmethod
    async def create_artifact(
        self,
        *,
        project_id: UUID,
        artifact_create: BlackboardArtifactCreate,
    ) -> BlackboardArtifact:
        pass

    @abstractmethod
    async def list_artifacts(
        self,
        *,
        project_id: UUID,
        task_id: Optional[UUID] = None,
        artifact_type: Optional[ArtifactType] = None,
        limit: Optional[int] = None,
    ) -> List[BlackboardArtifact]:
        pass

    @abstractmethod
    async def count_artifacts(
        self,
        *,
        project_id: UUID,
        task_id: Optional[UUID] = None,
        artifact_type: Optional[ArtifactType] = None,
    ) -> int:
        pass
    @abstractmethod
    async def create_approval(
        self,
        *,
        project_id: UUID,
        approval_create: ActionApprovalCreate,
    ) -> ActionApproval:
        pass

    @abstractmethod
    async def get_approval(
        self,
        *,
        project_id: UUID,
        approval_id: UUID,
    ) -> Optional[ActionApproval]:
        pass

    @abstractmethod
    async def resolve_approval(
        self,
        *,
        project_id: UUID,
        approval_id: UUID,
        resolve: ActionApprovalResolve,
    ) -> Optional[ActionApproval]:
        pass

    @abstractmethod
    async def list_approvals(
        self,
        *,
        project_id: UUID,
        status: Optional[ApprovalStatus] = None,
    ) -> List[ActionApproval]:
        pass
