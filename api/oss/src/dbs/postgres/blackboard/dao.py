from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import func, select, update

from oss.src.core.blackboard.interface import BlackboardDAOInterface
from oss.src.core.blackboard.types import (
    ActionApproval,
    ActionApprovalCreate,
    ActionApprovalResolve,
    ApprovalStatus,
    ArtifactType,
    BlackboardArtifact,
    BlackboardArtifactCreate,
    BlackboardConflictError,
    BlackboardTask,
    BlackboardTaskCreate,
    BlackboardTaskEdit,
    TaskStatus,
    validate_and_resolve_task_create,
    validate_and_resolve_task_edit,
)
from oss.src.dbs.postgres.blackboard.dbes import (
    ActionApprovalDBE,
    BlackboardArtifactDBE,
    BlackboardTaskDBE,
)
from oss.src.dbs.postgres.blackboard.mappings import (
    approval_dbe_from_create,
    approval_dto_from_dbe,
    artifact_dbe_from_create,
    artifact_dto_from_dbe,
    parse_task_dependencies,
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

    @staticmethod
    def _dbe_status(raw_status: Any) -> TaskStatus:
        return (
            TaskStatus(raw_status)
            if raw_status in TaskStatus._value2member_map_
            else TaskStatus.BACKLOG
        )

    async def _lock_project_tasks(
        self,
        *,
        session: Any,
        project_id: UUID,
    ) -> List[BlackboardTaskDBE]:
        stmt = (
            select(BlackboardTaskDBE)
            .filter(BlackboardTaskDBE.project_id == project_id)
            .filter(BlackboardTaskDBE.deleted_at.is_(None))
            .order_by(BlackboardTaskDBE.id.asc())
            .with_for_update()
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def create_task(
        self,
        *,
        project_id: UUID,
        task_create: BlackboardTaskCreate,
    ) -> BlackboardTask:
        async with self.engine.session() as session:
            existing_dbes = (
                await self._lock_project_tasks(session=session, project_id=project_id)
                if task_create.dependencies
                else []
            )
            existing_graph = {
                d.id: (self._dbe_status(d.status), parse_task_dependencies(d.dependencies))
                for d in existing_dbes
            }
            effective_status, clean_deps = validate_and_resolve_task_create(
                task_create=task_create,
                existing_tasks=existing_graph,
            )
            normalized_create = task_create.model_copy(
                update={
                    "status": effective_status,
                    "dependencies": clean_deps,
                }
            )
            dbe = task_dbe_from_create(project_id=project_id, dto=normalized_create)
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
        updated, _ = await self.update_task_and_unblock_dependents(
            project_id=project_id,
            task_id=task_id,
            task_edit=task_edit,
        )
        return updated

    async def update_task_and_unblock_dependents(
        self,
        *,
        project_id: UUID,
        task_id: UUID,
        task_edit: BlackboardTaskEdit,
    ) -> Tuple[Optional[BlackboardTask], List[BlackboardTask]]:
        async with self.engine.session() as session:
            dbes = await self._lock_project_tasks(session=session, project_id=project_id)
            by_id: Dict[UUID, BlackboardTaskDBE] = {d.id: d for d in dbes}
            target = by_id.get(task_id)
            if target is None:
                return None, []

            existing_graph: Dict[UUID, Tuple[TaskStatus, List[UUID]]] = {
                d.id: (self._dbe_status(d.status), parse_task_dependencies(d.dependencies))
                for d in dbes
            }
            effective_status, next_deps = validate_and_resolve_task_edit(
                task_id=task_id,
                task_edit=task_edit,
                existing_tasks=existing_graph,
            )

            task_dbe_apply_edit(dbe=target, dto=task_edit)
            target.status = effective_status.value
            if "dependencies" in task_edit.model_fields_set:
                target.dependencies = [str(d) for d in next_deps]
            session.add(target)

            unblocked_dbes: List[BlackboardTaskDBE] = []
            if effective_status == TaskStatus.DONE:
                done_ids = {
                    tid
                    for tid, (st, _) in existing_graph.items()
                    if st == TaskStatus.DONE
                }
                done_ids.add(task_id)
                now = datetime.now(timezone.utc)
                ordered_candidates = sorted(
                    dbes,
                    key=lambda row: (
                        row.created_at or datetime.min.replace(tzinfo=timezone.utc),
                        str(row.id),
                    ),
                )
                for candidate in ordered_candidates:
                    if candidate.id == task_id:
                        continue
                    cand_status, cand_deps = existing_graph[candidate.id]
                    if (
                        cand_status == TaskStatus.BLOCKED
                        and cand_deps
                        and task_id in cand_deps
                        and all(dep in done_ids for dep in cand_deps)
                    ):
                        candidate.status = TaskStatus.IN_PROGRESS.value
                        candidate.updated_at = now
                        session.add(candidate)
                        unblocked_dbes.append(candidate)

            await session.commit()
            await session.refresh(target)
            for candidate in unblocked_dbes:
                await session.refresh(candidate)

            return (
                task_dto_from_dbe(target),
                [task_dto_from_dbe(c) for c in unblocked_dbes],
            )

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

    async def count_tasks_by_status(
        self,
        *,
        project_id: UUID,
    ) -> Dict[TaskStatus, int]:
        async with self.engine.session() as session:
            stmt = (
                select(BlackboardTaskDBE.status, func.count(BlackboardTaskDBE.id))
                .filter(BlackboardTaskDBE.project_id == project_id)
                .filter(BlackboardTaskDBE.deleted_at.is_(None))
                .group_by(BlackboardTaskDBE.status)
            )
            result = await session.execute(stmt)
            counts: Dict[TaskStatus, int] = {}
            for raw_status, count_val in result.all():
                st = self._dbe_status(raw_status)
                counts[st] = counts.get(st, 0) + int(count_val or 0)
            return counts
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
        limit: Optional[int] = None,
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
                val = (
                    artifact_type.value
                    if isinstance(artifact_type, ArtifactType)
                    else artifact_type
                )
                stmt = stmt.filter(BlackboardArtifactDBE.type == val)

            stmt = stmt.order_by(BlackboardArtifactDBE.created_at.desc())
            if limit is not None and limit > 0:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            dbes = result.scalars().all()
            return [artifact_dto_from_dbe(d) for d in dbes]

    async def count_artifacts(
        self,
        *,
        project_id: UUID,
        task_id: Optional[UUID] = None,
        artifact_type: Optional[ArtifactType] = None,
    ) -> int:
        async with self.engine.session() as session:
            stmt = (
                select(func.count(BlackboardArtifactDBE.id))
                .filter(BlackboardArtifactDBE.project_id == project_id)
                .filter(BlackboardArtifactDBE.deleted_at.is_(None))
            )
            if task_id is not None:
                stmt = stmt.filter(BlackboardArtifactDBE.task_id == task_id)
            if artifact_type is not None:
                val = (
                    artifact_type.value
                    if isinstance(artifact_type, ArtifactType)
                    else artifact_type
                )
                stmt = stmt.filter(BlackboardArtifactDBE.type == val)
            result = await session.execute(stmt)
            return int(result.scalar_one() or 0)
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
        now = datetime.now(timezone.utc)
        resolved_status = (
            resolve.status.value
            if isinstance(resolve.status, ApprovalStatus)
            else str(resolve.status)
        )
        values: Dict[str, Any] = {
            "status": resolved_status,
            "resolved_at": now,
            "updated_at": now,
        }
        if "founder_notes" in resolve.model_fields_set:
            values["founder_notes"] = resolve.founder_notes

        async with self.engine.session() as session:
            cas_stmt = (
                update(ActionApprovalDBE)
                .where(ActionApprovalDBE.project_id == project_id)
                .where(ActionApprovalDBE.id == approval_id)
                .where(ActionApprovalDBE.deleted_at.is_(None))
                .where(ActionApprovalDBE.status == ApprovalStatus.PENDING.value)
                .values(**values)
            )
            cas_result = await session.execute(cas_stmt)
            if (cas_result.rowcount or 0) == 0:
                existing_stmt = (
                    select(ActionApprovalDBE)
                    .filter(ActionApprovalDBE.project_id == project_id)
                    .filter(ActionApprovalDBE.id == approval_id)
                    .filter(ActionApprovalDBE.deleted_at.is_(None))
                    .limit(1)
                )
                existing_dbe = (await session.execute(existing_stmt)).scalars().first()
                if existing_dbe is None:
                    return None
                raise BlackboardConflictError(
                    f"Approval {approval_id} has already been resolved "
                    f"with status '{existing_dbe.status}'."
                )

            await session.commit()
            refreshed_stmt = (
                select(ActionApprovalDBE)
                .filter(ActionApprovalDBE.project_id == project_id)
                .filter(ActionApprovalDBE.id == approval_id)
                .limit(1)
            )
            refreshed_dbe = (await session.execute(refreshed_stmt)).scalars().first()
            return approval_dto_from_dbe(refreshed_dbe) if refreshed_dbe else None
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
