from typing import List, Optional
from uuid import UUID

from sqlalchemy import select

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
from oss.src.dbs.postgres.blackboard.dbes import (
    ActionApprovalDBE,
    BlackboardArtifactDBE,
    BlackboardTaskDBE,
)
from oss.src.dbs.postgres.blackboard.mappings import (
    approval_dbe_apply_resolve,
    approval_dbe_from_create,
    approval_dto_from_dbe,
    artifact_dbe_from_create,
    artifact_dto_from_dbe,
    task_dbe_apply_edit,
    task_dbe_from_create,
    task_dto_from_dbe,
)
from oss.src.dbs.postgres.shared.engine import (
    TransactionsEngine,
    get_transactions_engine,
)


class BlackboardDAO(BlackboardDAOInterface):
    def __init__(self, engine: Optional[TransactionsEngine] = None):
        if engine is None:
            engine = get_transactions_engine()
        self.engine = engine

    # --- TASKS ------------------------------------------------------------- #

    async def create_task(
        self,
        *,
        project_id: UUID,
        task_create: BlackboardTaskCreate,
    ) -> BlackboardTask:
        dbe = task_dbe_from_create(project_id=project_id, dto=task_create)
        async with self.engine.session() as session:
            session.add(dbe)
            await session.commit()
            await session.refresh(dbe)
            return task_dto_from_dbe(dbe)

    async def get_task(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
    ) -> Optional[BlackboardTask]:
        async with self.engine.session() as session:
            stmt = (
                select(BlackboardTaskDBE)
                .filter(BlackboardTaskDBE.project_id == project_id)
                .filter(BlackboardTaskDBE.id == task_id)
                .filter(BlackboardTaskDBE.deleted_at.is_(None))
                .limit(1)
            )
            result = await session.execute(stmt)
            dbe = result.scalars().first()
            if not dbe:
                return None
            return task_dto_from_dbe(dbe)

    async def update_task(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        task_edit: BlackboardTaskEdit,
    ) -> Optional[BlackboardTask]:
        async with self.engine.session() as session:
            stmt = (
                select(BlackboardTaskDBE)
                .filter(BlackboardTaskDBE.project_id == project_id)
                .filter(BlackboardTaskDBE.id == task_id)
                .filter(BlackboardTaskDBE.deleted_at.is_(None))
                .limit(1)
            )
            result = await session.execute(stmt)
            dbe = result.scalars().first()
            if not dbe:
                return None

            task_dbe_apply_edit(dbe=dbe, dto=task_edit)
            session.add(dbe)
            await session.commit()
            await session.refresh(dbe)
            return task_dto_from_dbe(dbe)

    async def list_tasks(
        self,
        *,
        project_id: UUID,
        status: Optional[TaskStatus] = None,
        assignee_agent_id: Optional[UUID] = None,
    ) -> List[BlackboardTask]:
        async with self.engine.session() as session:
            stmt = (
                select(BlackboardTaskDBE)
                .filter(BlackboardTaskDBE.project_id == project_id)
                .filter(BlackboardTaskDBE.deleted_at.is_(None))
            )
            if status is not None:
                val = status.value if isinstance(status, TaskStatus) else status
                stmt = stmt.filter(BlackboardTaskDBE.status == val)
            if assignee_agent_id is not None:
                stmt = stmt.filter(BlackboardTaskDBE.assignee_agent_id == assignee_agent_id)

            stmt = stmt.order_by(BlackboardTaskDBE.created_at.asc())
            result = await session.execute(stmt)
            dbes = result.scalars().all()
            return [task_dto_from_dbe(d) for d in dbes]

    # --- ARTIFACTS --------------------------------------------------------- #

    async def create_artifact(
        self,
        *,
        project_id: UUID,
        artifact_create: BlackboardArtifactCreate,
    ) -> BlackboardArtifact:
        dbe = artifact_dbe_from_create(project_id=project_id, dto=artifact_create)
        async with self.engine.session() as session:
            session.add(dbe)
            await session.commit()
            await session.refresh(dbe)
            return artifact_dto_from_dbe(dbe)

    async def list_artifacts(
        self,
        *,
        project_id: UUID,
        task_id: Optional[UUID] = None,
        artifact_type: Optional[ArtifactType] = None,
    ) -> List[BlackboardArtifact]:
        async with self.engine.session() as session:
            stmt = (
                select(BlackboardArtifactDBE)
                .filter(BlackboardArtifactDBE.project_id == project_id)
                .filter(BlackboardArtifactDBE.deleted_at.is_(None))
            )
            if task_id is not None:
                stmt = stmt.filter(BlackboardArtifactDBE.task_id == task_id)
            if artifact_type is not None:
                val = artifact_type.value if isinstance(artifact_type, ArtifactType) else artifact_type
                stmt = stmt.filter(BlackboardArtifactDBE.type == val)

            stmt = stmt.order_by(BlackboardArtifactDBE.created_at.desc())
            result = await session.execute(stmt)
            dbes = result.scalars().all()
            return [artifact_dto_from_dbe(d) for d in dbes]

    # --- APPROVALS --------------------------------------------------------- #

    async def create_approval(
        self,
        *,
        project_id: UUID,
        approval_create: ActionApprovalCreate,
    ) -> ActionApproval:
        dbe = approval_dbe_from_create(project_id=project_id, dto=approval_create)
        async with self.engine.session() as session:
            session.add(dbe)
            await session.commit()
            await session.refresh(dbe)
            return approval_dto_from_dbe(dbe)

    async def get_approval(
        self,
        *,
        project_id: UUID,
        approval_id: UUID,
    ) -> Optional[ActionApproval]:
        async with self.engine.session() as session:
            stmt = (
                select(ActionApprovalDBE)
                .filter(ActionApprovalDBE.project_id == project_id)
                .filter(ActionApprovalDBE.id == approval_id)
                .filter(ActionApprovalDBE.deleted_at.is_(None))
                .limit(1)
            )
            result = await session.execute(stmt)
            dbe = result.scalars().first()
            if not dbe:
                return None
            return approval_dto_from_dbe(dbe)

    async def resolve_approval(
        self,
        *,
        project_id: UUID,
        approval_id: UUID,
        resolve: ActionApprovalResolve,
    ) -> Optional[ActionApproval]:
        async with self.engine.session() as session:
            stmt = (
                select(ActionApprovalDBE)
                .filter(ActionApprovalDBE.project_id == project_id)
                .filter(ActionApprovalDBE.id == approval_id)
                .filter(ActionApprovalDBE.deleted_at.is_(None))
                .limit(1)
            )
            result = await session.execute(stmt)
            dbe = result.scalars().first()
            if not dbe:
                return None

            approval_dbe_apply_resolve(dbe=dbe, dto=resolve)
            session.add(dbe)
            await session.commit()
            await session.refresh(dbe)
            return approval_dto_from_dbe(dbe)

    async def list_approvals(
        self,
        *,
        project_id: UUID,
        status: Optional[ApprovalStatus] = None,
    ) -> List[ActionApproval]:
        async with self.engine.session() as session:
            stmt = (
                select(ActionApprovalDBE)
                .filter(ActionApprovalDBE.project_id == project_id)
                .filter(ActionApprovalDBE.deleted_at.is_(None))
            )
            if status is not None:
                val = status.value if isinstance(status, ApprovalStatus) else status
                stmt = stmt.filter(ActionApprovalDBE.status == val)

            stmt = stmt.order_by(ActionApprovalDBE.created_at.desc())
            result = await session.execute(stmt)
            dbes = result.scalars().all()
            return [approval_dto_from_dbe(d) for d in dbes]
