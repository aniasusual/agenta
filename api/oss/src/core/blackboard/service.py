from typing import List, Optional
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
        # If task has dependencies and status is not explicitly set, determine if blocked
        if task_create.dependencies and task_create.status == TaskStatus.BACKLOG:
            all_tasks = await self.dao.list_tasks(project_id=project_id)
            done_ids = {t.id for t in all_tasks if t.status == TaskStatus.DONE}
            if not all(d in done_ids for d in task_create.dependencies):
                task_create.status = TaskStatus.BLOCKED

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
        task = await self.dao.update_task(
            project_id=project_id,
            task_id=task_id,
            task_edit=task_edit,
        )
        if not task:
            return None

        # Check dependency unblocking if task completed
        if task_edit.status == TaskStatus.DONE:
            await self._resolve_dependent_tasks(project_id=project_id, completed_task_id=task_id)

        if self.watch:
            await self.watch.publish_task_event(
                project_id=str(project_id),
                event="task_updated",
                task=task.model_dump(),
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

    async def _resolve_dependent_tasks(
        self,
        *,
        project_id: UUID,
        completed_task_id: UUID,
    ) -> None:
        """Find any tasks blocked on `completed_task_id` and unblock them if all
        their dependencies are now done."""
        all_tasks = await self.dao.list_tasks(project_id=project_id)
        done_ids = {t.id for t in all_tasks if t.status == TaskStatus.DONE}
        done_ids.add(completed_task_id)

        for candidate in all_tasks:
            if candidate.status == TaskStatus.BLOCKED and candidate.dependencies:
                if completed_task_id in candidate.dependencies:
                    # Check if all dependencies are satisfied
                    if all(dep in done_ids for dep in candidate.dependencies):
                        unblocked = await self.dao.update_task(
                            project_id=project_id,
                            task_id=candidate.id,
                            task_edit=BlackboardTaskEdit(status=TaskStatus.IN_PROGRESS),
                        )
                        if unblocked and self.watch:
                            await self.watch.publish_task_event(
                                project_id=str(project_id),
                                event="task_unblocked",
                                task=unblocked.model_dump(),
                            )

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
    ) -> List[BlackboardArtifact]:
        return await self.dao.list_artifacts(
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
