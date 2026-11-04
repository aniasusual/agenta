from datetime import datetime, timezone
from typing import Dict, List, Optional
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from oss.src.apis.fastapi.blackboard.router import BlackboardRouter
from oss.src.core.blackboard.interface import BlackboardDAOInterface
from oss.src.core.blackboard.service import BlackboardService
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
    TaskPriority,
    TaskStatus,
)


class InMemoryBlackboardDAO(BlackboardDAOInterface):
    """In-memory mock of BlackboardDAO for fast, isolated unit testing."""

    def __init__(self):
        self.tasks: Dict[UUID, BlackboardTask] = {}
        self.artifacts: Dict[UUID, BlackboardArtifact] = {}
        self.approvals: Dict[UUID, ActionApproval] = {}

    async def create_task(self, *, project_id: UUID, task_create: BlackboardTaskCreate) -> BlackboardTask:
        task_id = uuid4()
        now = datetime.now(timezone.utc)
        task = BlackboardTask(
            id=task_id,
            project_id=project_id,
            title=task_create.title,
            description=task_create.description,
            assignee_agent_id=task_create.assignee_agent_id,
            status=task_create.status,
            priority=task_create.priority,
            dependencies=task_create.dependencies,
            step_id=task_create.step_id,
            commit_hash=task_create.commit_hash,
            created_at=now,
        )
        self.tasks[task_id] = task
        return task

    async def get_task(self, *, project_id: UUID, task_id: UUID) -> Optional[BlackboardTask]:
        task = self.tasks.get(task_id)
        if task and task.project_id == project_id:
            return task
        return None

    async def update_task(self, *, project_id: UUID, task_id: UUID, task_edit: BlackboardTaskEdit) -> Optional[BlackboardTask]:
        task = await self.get_task(project_id=project_id, task_id=task_id)
        if not task:
            return None
        data = task.model_dump()
        for k, v in task_edit.model_dump(exclude_unset=True).items():
            if v is not None:
                data[k] = v
        data["updated_at"] = datetime.now(timezone.utc)
        updated = BlackboardTask(**data)
        self.tasks[task_id] = updated
        return updated

    async def list_tasks(self, *, project_id: UUID, status: Optional[TaskStatus] = None, assignee_agent_id: Optional[UUID] = None) -> List[BlackboardTask]:
        results = [t for t in self.tasks.values() if t.project_id == project_id]
        if status is not None:
            results = [t for t in results if t.status == status]
        if assignee_agent_id is not None:
            results = [t for t in results if t.assignee_agent_id == assignee_agent_id]
        return results

    async def create_artifact(self, *, project_id: UUID, artifact_create: BlackboardArtifactCreate) -> BlackboardArtifact:
        art_id = uuid4()
        now = datetime.now(timezone.utc)
        artifact = BlackboardArtifact(
            id=art_id,
            project_id=project_id,
            task_id=artifact_create.task_id,
            agent_id=artifact_create.agent_id,
            type=artifact_create.type,
            title=artifact_create.title,
            data=artifact_create.data,
            created_at=now,
        )
        self.artifacts[art_id] = artifact
        return artifact

    async def list_artifacts(self, *, project_id: UUID, task_id: Optional[UUID] = None, artifact_type: Optional[ArtifactType] = None) -> List[BlackboardArtifact]:
        results = [a for a in self.artifacts.values() if a.project_id == project_id]
        if task_id is not None:
            results = [a for a in results if a.task_id == task_id]
        if artifact_type is not None:
            results = [a for a in results if a.type == artifact_type]
        return results

    async def create_approval(self, *, project_id: UUID, approval_create: ActionApprovalCreate) -> ActionApproval:
        app_id = uuid4()
        now = datetime.now(timezone.utc)
        approval = ActionApproval(
            id=app_id,
            project_id=project_id,
            agent_id=approval_create.agent_id,
            task_id=approval_create.task_id,
            action_type=approval_create.action_type,
            payload=approval_create.payload,
            status=ApprovalStatus.PENDING,
            created_at=now,
        )
        self.approvals[app_id] = approval
        return approval

    async def get_approval(self, *, project_id: UUID, approval_id: UUID) -> Optional[ActionApproval]:
        app = self.approvals.get(approval_id)
        if app and app.project_id == project_id:
            return app
        return None

    async def resolve_approval(self, *, project_id: UUID, approval_id: UUID, resolve: ActionApprovalResolve) -> Optional[ActionApproval]:
        app = await self.get_approval(project_id=project_id, approval_id=approval_id)
        if not app:
            return None
        data = app.model_dump()
        data["status"] = resolve.status
        data["founder_notes"] = resolve.founder_notes
        data["resolved_at"] = datetime.now(timezone.utc)
        updated = ActionApproval(**data)
        self.approvals[approval_id] = updated
        return updated

    async def list_approvals(self, *, project_id: UUID, status: Optional[ApprovalStatus] = None) -> List[ActionApproval]:
        results = [a for a in self.approvals.values() if a.project_id == project_id]
        if status is not None:
            results = [a for a in results if a.status == status]
        return results


@pytest.mark.asyncio
async def test_blackboard_service_dependency_unblocking():
    dao = InMemoryBlackboardDAO()
    mock_watch = AsyncMock()
    service = BlackboardService(blackboard_dao=dao, watch_publisher=mock_watch)

    project_id = uuid4()

    # 1. Create Task A (Prerequisite)
    task_a = await service.create_task(
        project_id=project_id,
        task_create=BlackboardTaskCreate(
            title="Task A: Deploy Backend API",
            status=TaskStatus.IN_PROGRESS,
        ),
    )
    assert task_a.status == TaskStatus.IN_PROGRESS

    # 2. Create Task B (Dependent on Task A)
    task_b = await service.create_task(
        project_id=project_id,
        task_create=BlackboardTaskCreate(
            title="Task B: Launch Marketing Campaign",
            status=TaskStatus.BACKLOG,
            dependencies=[task_a.id],
        ),
    )
    # Service automatically sets it to BLOCKED because dependency is not DONE
    assert task_b.status == TaskStatus.BLOCKED

    # 3. Mark Task A as DONE
    await service.update_task(
        project_id=project_id,
        task_id=task_a.id,
        task_edit=BlackboardTaskEdit(status=TaskStatus.DONE),
    )

    # 4. Verify Task B was automatically unblocked to IN_PROGRESS
    refreshed_b = await service.get_task(project_id=project_id, task_id=task_b.id)
    assert refreshed_b.status == TaskStatus.IN_PROGRESS

    # 5. Verify watch publisher received task_unblocked event
    unblocked_calls = [
        call for call in mock_watch.publish_task_event.call_args_list
        if call.kwargs.get("event") == "task_unblocked"
    ]
    assert len(unblocked_calls) == 1
    assert unblocked_calls[0].kwargs["task"]["id"] == task_b.id


def test_blackboard_fastapi_router_end_to_end():
    dao = InMemoryBlackboardDAO()
    service = BlackboardService(blackboard_dao=dao, watch_publisher=None)
    router = BlackboardRouter(blackboard_service=service)

    app = FastAPI()
    app.include_router(router.router, prefix="/blackboard")
    client = TestClient(app)

    project_id = str(uuid4())

    # 1. POST /blackboard/tasks
    create_res = client.post(
        f"/blackboard/tasks?project_id={project_id}",
        json={
            "title": "Add WhatsApp Support Gateway",
            "description": "Connect WhatsApp Cloud API webhook",
            "priority": "high",
        },
    )
    assert create_res.status_code == 201
    task_data = create_res.json()["task"]
    task_id = task_data["id"]
    assert task_data["title"] == "Add WhatsApp Support Gateway"
    assert task_data["priority"] == "high"
    assert task_data["status"] == "backlog"

    # 2. GET /blackboard/tasks
    list_res = client.get(f"/blackboard/tasks?project_id={project_id}")
    assert list_res.status_code == 200
    assert list_res.json()["count"] == 1

    # 3. PATCH /blackboard/tasks/{task_id}
    patch_res = client.patch(
        f"/blackboard/tasks/{task_id}?project_id={project_id}",
        json={
            "status": "in_progress",
            "commit_hash": "git_sha_12345",
        },
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["task"]["status"] == "in_progress"
    assert patch_res.json()["task"]["commit_hash"] == "git_sha_12345"

    # 4. POST /blackboard/artifacts
    artifact_res = client.post(
        f"/blackboard/artifacts?project_id={project_id}",
        json={
            "task_id": task_id,
            "type": "live_url",
            "title": "Local Dev Server",
            "data": {"url": "http://localhost:5173"},
        },
    )
    assert artifact_res.status_code == 201
    assert artifact_res.json()["artifact"]["type"] == "live_url"
    assert artifact_res.json()["artifact"]["data"]["url"] == "http://localhost:5173"

    # 5. GET /blackboard/artifacts
    arts_res = client.get(f"/blackboard/artifacts?project_id={project_id}")
    assert arts_res.status_code == 200
    assert arts_res.json()["count"] == 1

    # 6. POST /blackboard/approvals
    approval_res = client.post(
        f"/blackboard/approvals?project_id={project_id}",
        json={
            "task_id": task_id,
            "action_type": "deploy_prod",
            "payload": {"environment": "production"},
        },
    )
    assert approval_res.status_code == 201
    approval_id = approval_res.json()["approval"]["id"]
    assert approval_res.json()["approval"]["status"] == "pending"

    # 7. POST /blackboard/approvals/{id}/resolve
    resolve_res = client.post(
        f"/blackboard/approvals/{approval_id}/resolve?project_id={project_id}",
        json={
            "status": "approved",
            "founder_notes": "Approved by founder via 1-click",
        },
    )
    assert resolve_res.status_code == 200
    assert resolve_res.json()["approval"]["status"] == "approved"
    assert resolve_res.json()["approval"]["founder_notes"] == "Approved by founder via 1-click"

    # 8. GET /blackboard/approvals
    approvals_res = client.get(f"/blackboard/approvals?project_id={project_id}&status=approved")
    assert approvals_res.status_code == 200
    assert approvals_res.json()["count"] == 1
