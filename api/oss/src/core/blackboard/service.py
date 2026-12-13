from typing import Dict, List, Optional
from uuid import UUID

from oss.src.core.blackboard.interface import BlackboardDAOInterface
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
from oss.src.dbs.redis.blackboard.watch import BlackboardWatchPublisher
from oss.src.utils.logging import get_module_logger

log = get_module_logger(__name__)


class BlackboardService:
    """Core domain service for the company blackboard.

    Coordinates task lifecycle, dependency graph unblocking, artifact ingestion,
    founder action approvals, and real-time Redis event broadcasting.
    """

    def __init__(
        self,
        *,
        blackboard_dao: BlackboardDAOInterface,
        watch_publisher: Optional[BlackboardWatchPublisher] = None,
    ):
        self.dao = blackboard_dao
        self.watch = watch_publisher

    # --- TASKS ------------------------------------------------------------- #

    async def create_task(
        self,
        *,
        project_id: UUID,
        task_create: BlackboardTaskCreate,
    ) -> BlackboardTask:
        task = await self.dao.create_task(
            project_id=project_id,
            task_create=task_create,
        )

        if self.watch:
            await self.watch.publish_task_event(
                project_id=str(project_id),
                event="task_created",
                task=task.model_dump(),
            )

        return task

    async def get_task(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
    ) -> Optional[BlackboardTask]:
        return await self.dao.get_task(
            project_id=project_id,
            task_id=task_id,
        )

    async def update_task(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        task_edit: BlackboardTaskEdit,
    ) -> Optional[BlackboardTask]:
        task, unblocked_tasks = await self.dao.update_task_and_unblock_dependents(
            project_id=project_id,
            task_id=task_id,
            task_edit=task_edit,
        )
        if not task:
            return None

        if self.watch:
            await self.watch.publish_task_event(
                project_id=str(project_id),
                event="task_updated",
                task=task.model_dump(),
            )
            for unblocked in unblocked_tasks:
                await self.watch.publish_task_event(
                    project_id=str(project_id),
                    event="task_unblocked",
                    task=unblocked.model_dump(),
                )

        return task

    async def list_tasks(
        self,
        *,
        project_id: UUID,
        status: Optional[TaskStatus] = None,
        assignee_agent_id: Optional[UUID] = None,
    ) -> List[BlackboardTask]:
        return await self.dao.list_tasks(
            project_id=project_id,
            status=status,
            assignee_agent_id=assignee_agent_id,
        )

    async def count_tasks_by_status(
        self,
        *,
        project_id: UUID,
    ) -> Dict[TaskStatus, int]:
        return await self.dao.count_tasks_by_status(project_id=project_id)
    # --- ARTIFACTS --------------------------------------------------------- #

    async def create_artifact(
        self,
        *,
        project_id: UUID,
        artifact_create: BlackboardArtifactCreate,
    ) -> BlackboardArtifact:
        artifact = await self.dao.create_artifact(
            project_id=project_id,
            artifact_create=artifact_create,
        )
        if self.watch:
            await self.watch.publish_artifact_event(
                project_id=str(project_id),
                event="artifact_created",
                artifact=artifact.model_dump(),
            )
        return artifact

    async def list_artifacts(
        self,
        *,
        project_id: UUID,
        task_id: Optional[UUID] = None,
        artifact_type: Optional[ArtifactType] = None,
        limit: Optional[int] = None,
    ) -> List[BlackboardArtifact]:
        return await self.dao.list_artifacts(
            project_id=project_id,
            task_id=task_id,
            artifact_type=artifact_type,
            limit=limit,
        )

    async def count_artifacts(
        self,
        *,
        project_id: UUID,
        task_id: Optional[UUID] = None,
        artifact_type: Optional[ArtifactType] = None,
    ) -> int:
        return await self.dao.count_artifacts(
            project_id=project_id,
            task_id=task_id,
            artifact_type=artifact_type,
        )
    # --- APPROVALS --------------------------------------------------------- #

    async def create_approval(
        self,
        *,
        project_id: UUID,
        approval_create: ActionApprovalCreate,
    ) -> ActionApproval:
        approval = await self.dao.create_approval(
            project_id=project_id,
            approval_create=approval_create,
        )
        if self.watch:
            await self.watch.publish_approval_event(
                project_id=str(project_id),
                event="approval_requested",
                approval=approval.model_dump(),
            )
        return approval

    async def get_approval(
        self,
        *,
        project_id: UUID,
        approval_id: UUID,
    ) -> Optional[ActionApproval]:
        return await self.dao.get_approval(
            project_id=project_id,
            approval_id=approval_id,
        )

    async def resolve_approval(
        self,
        *,
        project_id: UUID,
        approval_id: UUID,
        resolve: ActionApprovalResolve,
    ) -> Optional[ActionApproval]:
        approval = await self.dao.resolve_approval(
            project_id=project_id,
            approval_id=approval_id,
            resolve=resolve,
        )
        if approval and self.watch:
            await self.watch.publish_approval_event(
                project_id=str(project_id),
                event="approval_resolved",
                approval=approval.model_dump(),
            )
        return approval

    async def list_approvals(
        self,
        *,
        project_id: UUID,
        status: Optional[ApprovalStatus] = None,
    ) -> List[ActionApproval]:
        return await self.dao.list_approvals(
            project_id=project_id,
            status=status,
        )
