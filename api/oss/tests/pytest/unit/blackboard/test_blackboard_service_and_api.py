from datetime import datetime, timezone
from typing import Dict, List, Optional
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from starlette.testclient import TestClient

from oss.src.apis.fastapi.blackboard.router import BlackboardRouter
from oss.src.core.access.permissions.types import Permission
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


def _make_scoped_blackboard_app(
    router: BlackboardRouter,
) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def inject_auth_scope(request: Request, call_next):
        auth_proj = request.headers.get("x-test-auth-project-id")
        auth_user = request.headers.get("x-test-auth-user-id")
        if auth_proj:
            request.state.project_id = auth_proj
        if auth_user:
            request.state.user_id = auth_user
        return await call_next(request)

    app.include_router(router.router, prefix="/blackboard")
    return app


def test_blackboard_fastapi_router_end_to_end():
    dao = InMemoryBlackboardDAO()
    service = BlackboardService(blackboard_dao=dao, watch_publisher=None)
    router = BlackboardRouter(blackboard_service=service)

    project_id = str(uuid4())
    user_id = str(uuid4())
    auth_headers = {
        "x-test-auth-project-id": project_id,
        "x-test-auth-user-id": user_id,
    }

    app = _make_scoped_blackboard_app(router)
    client = TestClient(app)
    client.headers.update(auth_headers)

    with patch(
        "oss.src.apis.fastapi.blackboard.router.check_action_access",
        new_callable=AsyncMock,
        return_value=True,
    ):
        _run_blackboard_e2e_assertions(client, project_id)


def _run_blackboard_e2e_assertions(client: TestClient, project_id: str) -> None:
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


def test_blackboard_router_rejects_unauthenticated_cross_tenant_idor_and_forbidden_rbac():
    dao = InMemoryBlackboardDAO()
    service = BlackboardService(blackboard_dao=dao, watch_publisher=None)
    router = BlackboardRouter(blackboard_service=service)
    app = _make_scoped_blackboard_app(router)

    project_a = str(uuid4())
    project_b = str(uuid4())
    user_a = str(uuid4())

    # Seed a real task, artifact, and approval in Project A & Project B so every route has real IDs
    with patch(
        "oss.src.apis.fastapi.blackboard.router.check_action_access",
        new_callable=AsyncMock,
        return_value=True,
    ):
        seed_a = TestClient(app)
        seed_a.headers.update({"x-test-auth-project-id": project_a, "x-test-auth-user-id": user_a})
        a_task = seed_a.post("/blackboard/tasks", json={"title": "Project A Task"}).json()["task"]
        a_app = seed_a.post(
            "/blackboard/approvals",
            json={"action_type": "publish_post", "payload": {"body": "hello"}},
        ).json()["approval"]

        seed_b = TestClient(app)
        seed_b.headers.update({"x-test-auth-project-id": project_b, "x-test-auth-user-id": str(uuid4())})
        b_task = seed_b.post("/blackboard/tasks", json={"title": "Secret B Roadmap"}).json()["task"]
        b_app = seed_b.post(
            "/blackboard/approvals",
            json={"action_type": "deploy_prod", "payload": {"env": "prod"}},
        ).json()["approval"]

    def all_12_endpoint_Specs(target_proj: str, target_task_id: str, target_app_id: str):
        q = f"?project_id={target_proj}" if target_proj else ""
        return [
            ("POST", f"/blackboard/tasks{q}", {"title": "New Task"}, False),
            ("GET", f"/blackboard/tasks{q}", None, True),
            ("GET", f"/blackboard/tasks/{target_task_id}{q}", None, True),
            ("PATCH", f"/blackboard/tasks/{target_task_id}{q}", {"status": "in_progress"}, False),
            ("POST", f"/blackboard/artifacts{q}", {"type": "research", "title": "Art", "data": {}}, False),
            ("GET", f"/blackboard/artifacts{q}", None, True),
            ("POST", f"/blackboard/approvals{q}", {"action_type": "publish_post", "payload": {}}, False),
            ("GET", f"/blackboard/approvals{q}", None, True),
            ("GET", f"/blackboard/approvals/{target_app_id}{q}", None, True),
            ("POST", f"/blackboard/approvals/{target_app_id}/resolve{q}", {"status": "approved"}, False),
            ("GET", f"/blackboard/briefing{q}", None, True),
            ("GET", f"/blackboard/watch{q}", None, True),
        ]

    def call_ep(c: TestClient, method: str, url: str, body):
        if method == "GET":
            return c.get(url)
        if method == "POST":
            return c.post(url, json=body)
        if method == "PATCH":
            return c.patch(url, json=body)
        raise AssertionError(f"Unexpected method {method}")

    # Vector 1: Completely unauthenticated -> all 12 endpoints return 401 even when ?project_id= is supplied
    unauth_client = TestClient(app)
    for method, url, body, _is_read in all_12_endpoint_Specs(project_a, a_task["id"], a_app["id"]):
        res = call_ep(unauth_client, method, url, body)
        assert res.status_code == 401, f"Expected 401 on unauth {method} {url}, got {res.status_code}"

    # Vector 2: Partial auth state (missing user_id OR missing project_id) -> all 12 endpoints return 401
    for partial_headers in [
        {"x-test-auth-project-id": project_a},
        {"x-test-auth-user-id": user_a},
    ]:
        partial_client = TestClient(app)
        partial_client.headers.update(partial_headers)
        for method, url, body, _is_read in all_12_endpoint_Specs(project_a, a_task["id"], a_app["id"]):
            res = call_ep(partial_client, method, url, body)
            assert res.status_code == 401, f"Expected 401 on partial {partial_headers} {method} {url}"

    # Vector 3: Malformed non-UUID request.state.project_id -> all 12 endpoints return 403
    malformed_client = TestClient(app)
    malformed_client.headers.update(
        {"x-test-auth-project-id": "not-a-valid-uuid", "x-test-auth-user-id": user_a}
    )
    for method, url, body, _is_read in all_12_endpoint_Specs("", a_task["id"], a_app["id"]):
        res = call_ep(malformed_client, method, url, body)
        assert res.status_code == 403, f"Expected 403 on malformed project_id {method} {url}"

    tenant_a_client = TestClient(app)
    tenant_a_client.headers.update(
        {"x-test-auth-project-id": project_a, "x-test-auth-user-id": user_a}
    )

    # Vector 4: Cross-tenant IDOR (Project A principal passing ?project_id=Project_B) -> all 12 endpoints return 403
    with patch(
        "oss.src.apis.fastapi.blackboard.router.check_action_access",
        new_callable=AsyncMock,
        return_value=True,
    ):
        for method, url, body, _is_read in all_12_endpoint_Specs(project_b, b_task["id"], b_app["id"]):
            res = call_ep(tenant_a_client, method, url, body)
            assert res.status_code == 403, f"Expected 403 on cross-tenant {method} {url}, got {res.status_code}"

        # Without ?project_id= override, Project B's task/approval IDs are isolated (404 under Project A)
        assert tenant_a_client.get(f"/blackboard/tasks/{b_task['id']}").status_code == 404
        assert tenant_a_client.patch(f"/blackboard/tasks/{b_task['id']}", json={"status": "done"}).status_code == 404
        assert tenant_a_client.get(f"/blackboard/approvals/{b_app['id']}").status_code == 404
        assert tenant_a_client.post(
            f"/blackboard/approvals/{b_app['id']}/resolve",
            json={"status": "approved"},
        ).status_code == 404

    # Vector 5: Read-only Viewer RBAC (VIEW_WORKFLOWS=True, EDIT_WORKFLOWS=False) across all 12 endpoints
    async def viewer_only_access(*, user_uid: str, project_id: str, permission: Permission):
        assert user_uid == user_a
        assert project_id == project_a
        return permission == Permission.VIEW_WORKFLOWS

    with (
        patch(
            "oss.src.apis.fastapi.blackboard.router.check_action_access",
            side_effect=viewer_only_access,
        ),
        patch(
            "oss.src.apis.fastapi.blackboard.router.watch_event_stream",
            return_value=iter([b": heartbeat\n\n"]),
        ),
    ):
        for method, url, body, is_read in all_12_endpoint_Specs(project_a, a_task["id"], a_app["id"]):
            res = call_ep(tenant_a_client, method, url, body)
            if is_read:
                assert res.status_code == 200, f"Viewer should pass read {method} {url}, got {res.status_code}"
            else:
                assert res.status_code == 403, f"Viewer must be 403 on write {method} {url}, got {res.status_code}"

    # Vector 6: Zero-permission principal (check_action_access -> False for everything) -> all 12 endpoints return 403
    with patch(
        "oss.src.apis.fastapi.blackboard.router.check_action_access",
        new_callable=AsyncMock,
        return_value=False,
    ):
        for method, url, body, _is_read in all_12_endpoint_Specs(project_a, a_task["id"], a_app["id"]):
            res = call_ep(tenant_a_client, method, url, body)
            assert res.status_code == 403, f"Zero-perm principal must be 403 on {method} {url}, got {res.status_code}"
