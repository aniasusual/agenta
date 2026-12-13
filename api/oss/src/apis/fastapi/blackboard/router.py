from typing import Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from starlette.responses import StreamingResponse

from oss.src.apis.fastapi.blackboard.models import (
    ApprovalCreateRequest,
    ApprovalResolveRequest,
    ApprovalResponse,
    ApprovalsListResponse,
    ArtifactCreateRequest,
    ArtifactResponse,
    ArtifactsListResponse,
    TaskCreateRequest,
    TaskEditRequest,
    TaskResponse,
    TasksListResponse,
)
from oss.src.apis.fastapi.sessions.watch import watch_event_stream
from oss.src.apis.fastapi.shared.exceptions import FORBIDDEN_EXCEPTION
from oss.src.core.access.permissions.service import check_action_access
from oss.src.core.access.permissions.types import Permission
from oss.src.core.blackboard.service import BlackboardService
from oss.src.core.blackboard.types import (
    ActionApprovalCreate,
    ActionApprovalResolve,
    ApprovalStatus,
    ArtifactType,
    BlackboardArtifactCreate,
    BlackboardConflictError,
    BlackboardTaskCreate,
    BlackboardTaskEdit,
    BlackboardValidationError,
    TaskStatus,
)
from oss.src.dbs.redis.blackboard.watch import blackboard_watch_channel
from oss.src.dbs.redis.shared.engine import get_streams_engine
from oss.src.utils.logging import get_module_logger

log = get_module_logger(__name__)


async def _authorize_project_id(
    request: Request,
    *,
    permission: Permission,
    project_id: Optional[UUID] = None,
) -> UUID:
    raw_state_project_id = getattr(request.state, "project_id", None)
    raw_state_user_id = getattr(request.state, "user_id", None)
    if not raw_state_project_id or not raw_state_user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user_id and project_id context is required",
        )
    try:
        authorized_project_id = UUID(str(raw_state_project_id))
    except (ValueError, TypeError):
        raise FORBIDDEN_EXCEPTION

    if project_id is not None and project_id != authorized_project_id:
        raise FORBIDDEN_EXCEPTION

    if not await check_action_access(
        user_uid=request.state.user_id,
        project_id=str(authorized_project_id),
        permission=permission,
    ):
        raise FORBIDDEN_EXCEPTION

    return authorized_project_id

class BlackboardRouter:
    """FastAPI router for the autonomous company blackboard."""

    def __init__(self, *, blackboard_service: BlackboardService):
        self.service = blackboard_service
        self.router = APIRouter()

        # Tasks
        self.router.add_api_route(
            "/tasks",
            self.create_task,
            methods=["POST"],
            operation_id="create_blackboard_task",
            status_code=status.HTTP_201_CREATED,
            response_model=TaskResponse,
        )
        self.router.add_api_route(
            "/tasks",
            self.list_tasks,
            methods=["GET"],
            operation_id="list_blackboard_tasks",
            status_code=status.HTTP_200_OK,
            response_model=TasksListResponse,
        )
        self.router.add_api_route(
            "/tasks/{task_id}",
            self.get_task,
            methods=["GET"],
            operation_id="get_blackboard_task",
            status_code=status.HTTP_200_OK,
            response_model=TaskResponse,
        )
        self.router.add_api_route(
            "/tasks/{task_id}",
            self.update_task,
            methods=["PATCH"],
            operation_id="update_blackboard_task",
            status_code=status.HTTP_200_OK,
            response_model=TaskResponse,
        )

        # Artifacts
        self.router.add_api_route(
            "/artifacts",
            self.create_artifact,
            methods=["POST"],
            operation_id="create_blackboard_artifact",
            status_code=status.HTTP_201_CREATED,
            response_model=ArtifactResponse,
        )
        self.router.add_api_route(
            "/artifacts",
            self.list_artifacts,
            methods=["GET"],
            operation_id="list_blackboard_artifacts",
            status_code=status.HTTP_200_OK,
            response_model=ArtifactsListResponse,
        )

        # Approvals
        self.router.add_api_route(
            "/approvals",
            self.create_approval,
            methods=["POST"],
            operation_id="create_blackboard_approval",
            status_code=status.HTTP_201_CREATED,
            response_model=ApprovalResponse,
        )
        self.router.add_api_route(
            "/approvals",
            self.list_approvals,
            methods=["GET"],
            operation_id="list_blackboard_approvals",
            status_code=status.HTTP_200_OK,
            response_model=ApprovalsListResponse,
        )
        self.router.add_api_route(
            "/approvals/{approval_id}",
            self.get_approval,
            methods=["GET"],
            operation_id="get_blackboard_approval",
            status_code=status.HTTP_200_OK,
            response_model=ApprovalResponse,
        )
        self.router.add_api_route(
            "/approvals/{approval_id}/resolve",
            self.resolve_approval,
            methods=["POST"],
            operation_id="resolve_blackboard_approval",
            status_code=status.HTTP_200_OK,
            response_model=ApprovalResponse,
        )

        # Real-time SSE Watch
        self.router.add_api_route(
            "/watch",
            self.watch_blackboard,
            methods=["GET"],
            operation_id="watch_blackboard_events",
            status_code=status.HTTP_200_OK,
        )
        # Chief of Staff Situational Briefing
        self.router.add_api_route(
            "/briefing",
            self.get_briefing,
            methods=["GET"],
            operation_id="get_chief_of_staff_briefing",
            status_code=status.HTTP_200_OK,
        )

    # --- TASKS ENDPOINTS --------------------------------------------------- #

    async def create_task(
        self,
        *,
        request: Request,
        body: TaskCreateRequest,
        project_id: Optional[UUID] = Query(None),
    ) -> TaskResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.EDIT_WORKFLOWS, project_id=project_id
        )
        dto = BlackboardTaskCreate(**body.model_dump())
        try:
            task = await self.service.create_task(
                project_id=resolved_project_id,
                task_create=dto,
            )
        except BlackboardValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return TaskResponse(task=task)

    async def list_tasks(
        self,
        *,
        request: Request,
        project_id: Optional[UUID] = Query(None),
        status: Optional[TaskStatus] = Query(None),
        assignee_agent_id: Optional[UUID] = Query(None),
    ) -> TasksListResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.VIEW_WORKFLOWS, project_id=project_id
        )
        tasks = await self.service.list_tasks(
            project_id=resolved_project_id,
            status=status,
            assignee_agent_id=assignee_agent_id,
        )
        return TasksListResponse(count=len(tasks), tasks=tasks)

    async def get_task(
        self,
        *,
        request: Request,
        task_id: UUID,
        project_id: Optional[UUID] = Query(None),
    ) -> TaskResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.VIEW_WORKFLOWS, project_id=project_id
        )
        task = await self.service.get_task(
            project_id=resolved_project_id,
            task_id=task_id,
        )
        if not task:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Task {task_id} not found",
            )
        return TaskResponse(task=task)

    async def update_task(
        self,
        *,
        request: Request,
        task_id: UUID,
        body: TaskEditRequest,
        project_id: Optional[UUID] = Query(None),
    ) -> TaskResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.EDIT_WORKFLOWS, project_id=project_id
        )
        dto = BlackboardTaskEdit(**body.model_dump(exclude_unset=True))
        try:
            task = await self.service.update_task(
                project_id=resolved_project_id,
                task_id=task_id,
                task_edit=dto,
            )
        except BlackboardValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not task:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Task {task_id} not found",
            )
        return TaskResponse(task=task)

    # --- ARTIFACTS ENDPOINTS ----------------------------------------------- #

    async def create_artifact(
        self,
        *,
        request: Request,
        body: ArtifactCreateRequest,
        project_id: Optional[UUID] = Query(None),
    ) -> ArtifactResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.EDIT_WORKFLOWS, project_id=project_id
        )
        dto = BlackboardArtifactCreate(
            task_id=body.task_id,
            agent_id=body.agent_id,
            type=body.type,
            title=body.title,
            data=body.data,
        )
        artifact = await self.service.create_artifact(
            project_id=resolved_project_id,
            artifact_create=dto,
        )
        return ArtifactResponse(artifact=artifact)

    async def list_artifacts(
        self,
        *,
        request: Request,
        project_id: Optional[UUID] = Query(None),
        task_id: Optional[UUID] = Query(None),
        type: Optional[ArtifactType] = Query(None),
        limit: Optional[int] = Query(None, ge=1, le=500),
    ) -> ArtifactsListResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.VIEW_WORKFLOWS, project_id=project_id
        )
        artifacts = await self.service.list_artifacts(
            project_id=resolved_project_id,
            task_id=task_id,
            artifact_type=type,
            limit=limit,
        )
        return ArtifactsListResponse(count=len(artifacts), artifacts=artifacts)
    # --- APPROVALS ENDPOINTS ----------------------------------------------- #

    async def create_approval(
        self,
        *,
        request: Request,
        body: ApprovalCreateRequest,
        project_id: Optional[UUID] = Query(None),
    ) -> ApprovalResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.EDIT_WORKFLOWS, project_id=project_id
        )
        dto = ActionApprovalCreate(
            agent_id=body.agent_id,
            task_id=body.task_id,
            action_type=body.action_type,
            payload=body.payload,
        )
        approval = await self.service.create_approval(
            project_id=resolved_project_id,
            approval_create=dto,
        )
        return ApprovalResponse(approval=approval)

    async def list_approvals(
        self,
        *,
        request: Request,
        project_id: Optional[UUID] = Query(None),
        status: Optional[ApprovalStatus] = Query(None),
    ) -> ApprovalsListResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.VIEW_WORKFLOWS, project_id=project_id
        )
        approvals = await self.service.list_approvals(
            project_id=resolved_project_id,
            status=status,
        )
        return ApprovalsListResponse(count=len(approvals), approvals=approvals)

    async def get_approval(
        self,
        *,
        request: Request,
        approval_id: UUID,
        project_id: Optional[UUID] = Query(None),
    ) -> ApprovalResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.VIEW_WORKFLOWS, project_id=project_id
        )
        approval = await self.service.get_approval(
            project_id=resolved_project_id,
            approval_id=approval_id,
        )
        if not approval:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Approval {approval_id} not found",
            )
        return ApprovalResponse(approval=approval)

    async def resolve_approval(
        self,
        *,
        request: Request,
        approval_id: UUID,
        body: ApprovalResolveRequest,
        project_id: Optional[UUID] = Query(None),
    ) -> ApprovalResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.EDIT_WORKFLOWS, project_id=project_id
        )
        dto = ActionApprovalResolve(**body.model_dump(exclude_unset=True))
        try:
            approval = await self.service.resolve_approval(
                project_id=resolved_project_id,
                approval_id=approval_id,
                resolve=dto,
            )
        except BlackboardValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except BlackboardConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
        if not approval:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Approval {approval_id} not found",
            )
        return ApprovalResponse(approval=approval)

    # --- SSE REAL-TIME WATCH STREAM ---------------------------------------- #

    async def watch_blackboard(
        self,
        *,
        request: Request,
        project_id: Optional[UUID] = Query(None),
    ) -> StreamingResponse:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.VIEW_WORKFLOWS, project_id=project_id
        )
        stream = watch_event_stream(
            channel=blackboard_watch_channel(str(resolved_project_id)),
            pubsub_factory=lambda: get_streams_engine().get_redis().pubsub(),
            heartbeat_seconds=15.0,
            retry_milliseconds=2000,
        )
        return StreamingResponse(
            stream,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    # --- BRIEFING ENDPOINT ------------------------------------------------- #

    async def get_briefing(
        self,
        *,
        request: Request,
        project_id: Optional[UUID] = Query(None),
    ) -> dict:
        resolved_project_id = await _authorize_project_id(
            request, permission=Permission.VIEW_WORKFLOWS, project_id=project_id
        )
        from oss.src.core.blackboard.chief_of_staff import ChiefOfStaffEngine
        engine = ChiefOfStaffEngine(blackboard_service=self.service)
        return await engine.generate_briefing(project_id=resolved_project_id)
