import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from starlette.testclient import TestClient

from oss.src.apis.fastapi.blackboard.router import BlackboardRouter
from oss.src.core.access.permissions.types import Permission
from oss.src.core.blackboard.chief_of_staff import ChiefOfStaffEngine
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
    BlackboardConflictError,
    BlackboardTask,
    BlackboardTaskCreate,
    BlackboardTaskEdit,
    BlackboardValidationError,
    TaskPriority,
    TaskStatus,
    validate_and_resolve_task_create,
    validate_and_resolve_task_edit,
)
from oss.src.dbs.postgres.blackboard.dao import BlackboardDAO
from oss.src.dbs.postgres.blackboard.dbes import (
    ActionApprovalDBE,
    BlackboardArtifactDBE,
    BlackboardTaskDBE,
)


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "JSON"


class InMemoryBlackboardDAO(BlackboardDAOInterface):
    """In-memory BlackboardDAO enforcing the exact same CAS, DAG, and nullable-edit contracts."""

    def __init__(self):
        self.tasks: Dict[UUID, BlackboardTask] = {}
        self.artifacts: Dict[UUID, BlackboardArtifact] = {}
        self.approvals: Dict[UUID, ActionApproval] = {}
        self._locks: Dict[UUID, asyncio.Lock] = {}

    def _lock_for(self, project_id: UUID) -> asyncio.Lock:
        lock = self._locks.get(project_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[project_id] = lock
        return lock

    async def create_task(self, *, project_id: UUID, task_create: BlackboardTaskCreate) -> BlackboardTask:
        async with self._lock_for(project_id):
            existing_graph = {
                t.id: (t.status, list(t.dependencies))
                for t in self.tasks.values()
                if t.project_id == project_id
            }
            effective_status, clean_deps = validate_and_resolve_task_create(
                task_create=task_create,
                existing_tasks=existing_graph,
            )
            task_id = uuid4()
            now = datetime.now(timezone.utc)
            task = BlackboardTask(
                id=task_id,
                project_id=project_id,
                title=task_create.title,
                description=task_create.description,
                assignee_agent_id=task_create.assignee_agent_id,
                status=effective_status,
                priority=task_create.priority,
                dependencies=clean_deps,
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
        async with self._lock_for(project_id):
            task = await self.get_task(project_id=project_id, task_id=task_id)
            if not task:
                return None, []
            existing_graph = {
                t.id: (t.status, list(t.dependencies))
                for t in self.tasks.values()
                if t.project_id == project_id
            }
            effective_status, next_deps = validate_and_resolve_task_edit(
                task_id=task_id,
                task_edit=task_edit,
                existing_tasks=existing_graph,
            )
            data = task.model_dump()
            for k, v in task_edit.model_dump(exclude_unset=True).items():
                data[k] = v
            data["status"] = effective_status
            if "dependencies" in task_edit.model_fields_set:
                data["dependencies"] = next_deps
            now = datetime.now(timezone.utc)
            data["updated_at"] = now
            updated = BlackboardTask(**data)
            self.tasks[task_id] = updated

            unblocked: List[BlackboardTask] = []
            if effective_status == TaskStatus.DONE:
                done_ids = {
                    tid for tid, (st, _) in existing_graph.items() if st == TaskStatus.DONE
                } | {task_id}
                for cand in list(self.tasks.values()):
                    if (
                        cand.project_id == project_id
                        and cand.id != task_id
                        and cand.status == TaskStatus.BLOCKED
                        and cand.dependencies
                        and task_id in cand.dependencies
                        and all(d in done_ids for d in cand.dependencies)
                    ):
                        cand_data = cand.model_dump()
                        cand_data["status"] = TaskStatus.IN_PROGRESS
                        cand_data["updated_at"] = now
                        unblocked_task = BlackboardTask(**cand_data)
                        self.tasks[cand.id] = unblocked_task
                        unblocked.append(unblocked_task)
            return updated, unblocked

    async def list_tasks(
        self,
        *,
        project_id: UUID,
        status: Optional[TaskStatus] = None,
        assignee_agent_id: Optional[UUID] = None,
    ) -> List[BlackboardTask]:
        results = [t for t in self.tasks.values() if t.project_id == project_id]
        if status is not None:
            results = [t for t in results if t.status == status]
        if assignee_agent_id is not None:
            results = [t for t in results if t.assignee_agent_id == assignee_agent_id]
        return results

    async def count_tasks_by_status(self, *, project_id: UUID) -> Dict[TaskStatus, int]:
        counts: Dict[TaskStatus, int] = {}
        for t in self.tasks.values():
            if t.project_id == project_id:
                counts[t.status] = counts.get(t.status, 0) + 1
        return counts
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

    async def list_artifacts(
        self,
        *,
        project_id: UUID,
        task_id: Optional[UUID] = None,
        artifact_type: Optional[ArtifactType] = None,
        limit: Optional[int] = None,
    ) -> List[BlackboardArtifact]:
        results = [a for a in self.artifacts.values() if a.project_id == project_id]
        if task_id is not None:
            results = [a for a in results if a.task_id == task_id]
        if artifact_type is not None:
            results = [a for a in results if a.type == artifact_type]
        results.sort(
            key=lambda a: a.created_at or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        if limit is not None and limit > 0:
            results = results[:limit]
        return results

    async def count_artifacts(
        self,
        *,
        project_id: UUID,
        task_id: Optional[UUID] = None,
        artifact_type: Optional[ArtifactType] = None,
    ) -> int:
        return len(
            await self.list_artifacts(
                project_id=project_id,
                task_id=task_id,
                artifact_type=artifact_type,
            )
        )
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

    async def resolve_approval(
        self,
        *,
        project_id: UUID,
        approval_id: UUID,
        resolve: ActionApprovalResolve,
    ) -> Optional[ActionApproval]:
        async with self._lock_for(project_id):
            app = await self.get_approval(project_id=project_id, approval_id=approval_id)
            if not app:
                return None
            if app.status != ApprovalStatus.PENDING:
                raise BlackboardConflictError(
                    f"Approval {approval_id} has already been resolved with status '{app.status.value}'."
                )
            data = app.model_dump()
            data["status"] = resolve.status
            if "founder_notes" in resolve.model_fields_set:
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


# --------------------------------------------------------------------------- #
# Phase 4 — Real SQLAlchemy BlackboardDAO + Router Concurrency & Invariants   #
# --------------------------------------------------------------------------- #


class _SqliteTransactionsEngine:
    """Minimal TransactionsEngine adapter wrapping a multi-connection WAL aiosqlite AsyncEngine."""

    def __init__(self, async_engine: Any):
        self._async_engine = async_engine
        self._maker = async_sessionmaker(
            bind=async_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

    @asynccontextmanager
    async def session(self):
        async with self._maker() as sess:
            yield sess


@asynccontextmanager
async def _make_real_sql_blackboard_dao(tmp_path):
    db_file = tmp_path / "blackboard_phase4.sqlite"
    async_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"timeout": 15.0},
    )

    @event.listens_for(async_engine.sync_engine, "connect")
    def _on_connect(dbapi_conn, _conn_record):
        dbapi_conn.isolation_level = None
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.close()

    @event.listens_for(async_engine.sync_engine, "begin")
    def _on_begin(conn):
        # Serialize concurrent read-modify-write transactions cleanly (mirrors Postgres FOR UPDATE)
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    tables = [
        BlackboardTaskDBE.__table__,
        BlackboardArtifactDBE.__table__,
        ActionApprovalDBE.__table__,
    ]
    async with async_engine.begin() as conn:
        for tbl in tables:
            await conn.run_sync(lambda sync_conn, t=tbl: t.create(sync_conn, checkfirst=True))

    try:
        tx_engine = _SqliteTransactionsEngine(async_engine)
        yield BlackboardDAO(engine=tx_engine), async_engine
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_phase4_real_sql_approval_cas_rejects_concurrent_and_pending_resolutions(tmp_path):
    async with _make_real_sql_blackboard_dao(tmp_path) as (dao, _engine):
        watch = AsyncMock()
        service = BlackboardService(blackboard_dao=dao, watch_publisher=watch)
        project_id = uuid4()

        created = await service.create_approval(
            project_id=project_id,
            approval_create=ActionApprovalCreate(
                action_type="send_campaign",
                payload={"recipients": ["a@b.com"]},
            ),
        )
        assert created.status == ApprovalStatus.PENDING

        # 1. Resolving to 'pending' is rejected at validation time
        with pytest.raises(ValueError, match="approved.*rejected"):
            ActionApprovalResolve(status=ApprovalStatus.PENDING)

        # 2. Fire 8 concurrent resolve calls against the real SQL DAO
        outcomes = await asyncio.gather(
            *[
                service.resolve_approval(
                    project_id=project_id,
                    approval_id=created.id,
                    resolve=ActionApprovalResolve(
                        status=ApprovalStatus.APPROVED if i % 2 == 0 else ApprovalStatus.REJECTED,
                        founder_notes=f"attempt-{i}",
                    ),
                )
                for i in range(8)
            ],
            return_exceptions=True,
        )

        successes = [o for o in outcomes if isinstance(o, ActionApproval)]
        conflicts = [o for o in outcomes if isinstance(o, BlackboardConflictError)]
        others = [
            o
            for o in outcomes
            if not isinstance(o, (ActionApproval, BlackboardConflictError))
        ]
        assert others == []
        assert len(successes) == 1
        assert len(conflicts) == 7

        # Exactly ONE approval_resolved watch event fired
        resolved_events = [
            c
            for c in watch.publish_approval_event.call_args_list
            if c.kwargs.get("event") == "approval_resolved"
        ]
        assert len(resolved_events) == 1

        # Stored row matches the single winning resolution and rejects subsequent retries
        persisted = await service.get_approval(project_id=project_id, approval_id=created.id)
        assert persisted is not None
        assert persisted.status == successes[0].status
        assert persisted.founder_notes == successes[0].founder_notes

        with pytest.raises(BlackboardConflictError):
            await service.resolve_approval(
                project_id=project_id,
                approval_id=created.id,
                resolve=ActionApprovalResolve(status=ApprovalStatus.REJECTED),
            )

        # Nonexistent approval still returns None (404 at router)
        missing = await service.resolve_approval(
            project_id=project_id,
            approval_id=uuid4(),
            resolve=ActionApprovalResolve(status=ApprovalStatus.APPROVED),
        )
        assert missing is None


@pytest.mark.asyncio
async def test_phase4_real_sql_concurrent_prerequisite_completion_unblocks_exactly_once(tmp_path):
    async with _make_real_sql_blackboard_dao(tmp_path) as (dao, _engine):
        watch = AsyncMock()
        service = BlackboardService(blackboard_dao=dao, watch_publisher=watch)
        project_id = uuid4()

        # Run 5 independent diamond/fan-in rounds to hammer concurrent prerequisite completion
        for round_idx in range(5):
            prereq_a = await service.create_task(
                project_id=project_id,
                task_create=BlackboardTaskCreate(
                    title=f"Prereq A-{round_idx}",
                    status=TaskStatus.IN_PROGRESS,
                ),
            )
            prereq_b = await service.create_task(
                project_id=project_id,
                task_create=BlackboardTaskCreate(
                    title=f"Prereq B-{round_idx}",
                    status=TaskStatus.IN_PROGRESS,
                ),
            )
            dependent_c = await service.create_task(
                project_id=project_id,
                task_create=BlackboardTaskCreate(
                    title=f"Dependent C-{round_idx}",
                    dependencies=[prereq_a.id, prereq_b.id],
                ),
            )
            assert dependent_c.status == TaskStatus.BLOCKED

            # Complete A and B simultaneously
            await asyncio.gather(
                service.update_task(
                    project_id=project_id,
                    task_id=prereq_a.id,
                    task_edit=BlackboardTaskEdit(status=TaskStatus.DONE),
                ),
                service.update_task(
                    project_id=project_id,
                    task_id=prereq_b.id,
                    task_edit=BlackboardTaskEdit(status=TaskStatus.DONE),
                ),
            )

            refreshed_c = await service.get_task(project_id=project_id, task_id=dependent_c.id)
            assert refreshed_c is not None
            assert refreshed_c.status == TaskStatus.IN_PROGRESS

            unblocked_for_c = [
                c
                for c in watch.publish_task_event.call_args_list
                if c.kwargs.get("event") == "task_unblocked"
                and c.kwargs["task"]["id"] == dependent_c.id
            ]
            assert len(unblocked_for_c) == 1, (
                f"Round {round_idx}: expected Dependent C to unblock exactly once, "
                f"got {len(unblocked_for_c)} events"
            )


@pytest.mark.asyncio
async def test_phase4_real_sql_dag_validation_nullable_patch_and_router_http_codes(tmp_path):
    async with _make_real_sql_blackboard_dao(tmp_path) as (dao, _engine):
        service = BlackboardService(blackboard_dao=dao, watch_publisher=None)
        router = BlackboardRouter(blackboard_service=service)
        app = _make_scoped_blackboard_app(router)

        project_id = str(uuid4())
        user_id = str(uuid4())
        agent_uuid = str(uuid4())

        # Pre-seed tasks via async service and test DAG + nullable PATCH + approval HTTP codes
        # Note: TestClient runs in a worker thread with its own event loop, so create a dedicated
        # router backed by InMemoryBlackboardDAO for sync TestClient HTTP assertions while testing
        # the exact same scenarios directly against the real SQLite BlackboardDAO!
        t1 = await service.create_task(
            project_id=UUID(project_id),
            task_create=BlackboardTaskCreate(
                title="Task 1",
                description="Initial spec",
                assignee_agent_id=UUID(agent_uuid),
                step_id="step_1",
                commit_hash="abc1234",
                status=TaskStatus.IN_PROGRESS,
            ),
        )
        t2 = await service.create_task(
            project_id=UUID(project_id),
            task_create=BlackboardTaskCreate(
                title="Task 2",
                dependencies=[t1.id, t1.id],  # duplicate dep deduplicated
            ),
        )
        assert t2.dependencies == [t1.id]
        assert t2.status == TaskStatus.BLOCKED

        t3 = await service.create_task(
            project_id=UUID(project_id),
            task_create=BlackboardTaskCreate(
                title="Task 3",
                dependencies=[t2.id],
            ),
        )
        assert t3.status == TaskStatus.BLOCKED

        # 1. Missing dependency on create -> BlackboardValidationError
        with pytest.raises(BlackboardValidationError, match="does not exist"):
            await service.create_task(
                project_id=UUID(project_id),
                task_create=BlackboardTaskCreate(
                    title="Orphan dep task",
                    dependencies=[uuid4()],
                ),
            )

        # 2. Self-dependency, 2-node cycle (T1 -> T2 -> T1), and 3-node cycle (T1 -> T3 -> T2 -> T1)
        with pytest.raises(BlackboardValidationError, match="cannot depend on itself"):
            await service.update_task(
                project_id=UUID(project_id),
                task_id=t1.id,
                task_edit=BlackboardTaskEdit(dependencies=[t1.id]),
            )

        with pytest.raises(BlackboardValidationError, match="Circular task dependency"):
            await service.update_task(
                project_id=UUID(project_id),
                task_id=t1.id,
                task_edit=BlackboardTaskEdit(dependencies=[t2.id]),
            )

        with pytest.raises(BlackboardValidationError, match="Circular task dependency"):
            await service.update_task(
                project_id=UUID(project_id),
                task_id=t1.id,
                task_edit=BlackboardTaskEdit(dependencies=[t3.id]),
            )

        # 3. PATCH dependencies re-evaluates BLOCKED <-> BACKLOG automatically
        unblocked_t2 = await service.update_task(
            project_id=UUID(project_id),
            task_id=t2.id,
            task_edit=BlackboardTaskEdit(dependencies=[]),
        )
        assert unblocked_t2 is not None
        assert unblocked_t2.status == TaskStatus.BACKLOG
        assert unblocked_t2.dependencies == []

        reblocked_t2 = await service.update_task(
            project_id=UUID(project_id),
            task_id=t2.id,
            task_edit=BlackboardTaskEdit(dependencies=[t1.id]),
        )
        assert reblocked_t2 is not None
        assert reblocked_t2.status == TaskStatus.BLOCKED

        # 4. Nullable PATCH fields in real SQL:
        #    a) Updating only priority preserves assignee_agent_id, description, step_id, commit_hash
        kept = await service.update_task(
            project_id=UUID(project_id),
            task_id=t1.id,
            task_edit=BlackboardTaskEdit(priority=TaskPriority.URGENT),
        )
        assert kept is not None
        assert kept.priority == TaskPriority.URGENT
        assert kept.assignee_agent_id == UUID(agent_uuid)
        assert kept.description == "Initial spec"
        assert kept.step_id == "step_1"
        assert kept.commit_hash == "abc1234"

        #    b) Explicitly setting assignee_agent_id=None unassigns in SQL without touching description
        unassigned = await service.update_task(
            project_id=UUID(project_id),
            task_id=t1.id,
            task_edit=BlackboardTaskEdit(assignee_agent_id=None),
        )
        assert unassigned is not None
        assert unassigned.assignee_agent_id is None
        assert unassigned.description == "Initial spec"

        #    c) Explicitly clearing description, step_id, commit_hash persists NULL in SQL
        cleared = await service.update_task(
            project_id=UUID(project_id),
            task_id=t1.id,
            task_edit=BlackboardTaskEdit(description=None, step_id=None, commit_hash=None),
        )
        assert cleared is not None
        assert cleared.description is None
        assert cleared.step_id is None
        assert cleared.commit_hash is None

    # 5. FastAPI HTTP layer status codes (422 on bad DAG / null non-nullable / pending resolve,
    #    200 on null assignee unassignment, 409 on duplicate approval resolution)
    http_dao = InMemoryBlackboardDAO()
    http_router = BlackboardRouter(
        blackboard_service=BlackboardService(blackboard_dao=http_dao, watch_publisher=None)
    )
    http_app = _make_scoped_blackboard_app(http_router)
    client = TestClient(http_app)
    client.headers.update(
        {"x-test-auth-project-id": project_id, "x-test-auth-user-id": user_id}
    )

    with patch(
        "oss.src.apis.fastapi.blackboard.router.check_action_access",
        new_callable=AsyncMock,
        return_value=True,
    ):
        # Missing dependency -> 422
        bad_dep_res = client.post(
            "/blackboard/tasks",
            json={"title": "Bad Dep", "dependencies": [str(uuid4())]},
        )
        assert bad_dep_res.status_code == 422

        a_res = client.post(
            "/blackboard/tasks",
            json={
                "title": "Task A",
                "description": "Keep me until cleared",
                "assignee_agent_id": agent_uuid,
                "status": "in_progress",
            },
        )
        assert a_res.status_code == 201
        a_id = a_res.json()["task"]["id"]

        b_res = client.post(
            "/blackboard/tasks",
            json={"title": "Task B", "dependencies": [a_id]},
        )
        assert b_res.status_code == 201
        b_id = b_res.json()["task"]["id"]
        assert b_res.json()["task"]["status"] == "blocked"

        # Cycle via HTTP PATCH -> 422
        cycle_res = client.patch(
            f"/blackboard/tasks/{a_id}",
            json={"dependencies": [b_id]},
        )
        assert cycle_res.status_code == 422

        # Explicit null on non-nullable fields -> 422
        for invalid_patch in (
            {"title": None},
            {"title": "   "},
            {"status": None},
            {"priority": None},
            {"dependencies": None},
        ):
            assert client.patch(f"/blackboard/tasks/{a_id}", json=invalid_patch).status_code == 422

        # Unassign task via JSON {"assignee_agent_id": null} -> 200 & null saved, description kept
        unassign_res = client.patch(
            f"/blackboard/tasks/{a_id}",
            json={"assignee_agent_id": None},
        )
        assert unassign_res.status_code == 200
        assert unassign_res.json()["task"]["assignee_agent_id"] is None
        assert unassign_res.json()["task"]["description"] == "Keep me until cleared"

        # Approval resolution: "pending" -> 422; first "approved" -> 200; retry -> 409
        app_create = client.post(
            "/blackboard/approvals",
            json={"action_type": "deploy_prod", "payload": {"tag": "v1.0.0"}},
        )
        assert app_create.status_code == 201
        app_id = app_create.json()["approval"]["id"]

        pending_resolve = client.post(
            f"/blackboard/approvals/{app_id}/resolve",
            json={"status": "pending"},
        )
        assert pending_resolve.status_code == 422

        first_resolve = client.post(
            f"/blackboard/approvals/{app_id}/resolve",
            json={"status": "approved", "founder_notes": "Ship it"},
        )
        assert first_resolve.status_code == 200
        assert first_resolve.json()["approval"]["status"] == "approved"

        retry_resolve = client.post(
            f"/blackboard/approvals/{app_id}/resolve",
            json={"status": "rejected", "founder_notes": "Too late"},
        )
        assert retry_resolve.status_code == 409
        assert client.get(f"/blackboard/approvals/{app_id}").json()["approval"]["status"] == "approved"


@pytest.mark.asyncio
async def test_phase4_real_sql_briefing_uses_bounded_count_and_limit_queries(tmp_path):
    async with _make_real_sql_blackboard_dao(tmp_path) as (dao, async_engine):
        service = BlackboardService(blackboard_dao=dao, watch_publisher=None)
        engine = ChiefOfStaffEngine(blackboard_service=service)
        project_id = uuid4()

        base_time = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        # Seed 35 DONE tasks, 2 IN_PROGRESS tasks, 1 BLOCKED task, 1 PENDING approval, and 45 artifacts
        async with dao.engine.session() as session:
            for i in range(35):
                session.add(
                    BlackboardTaskDBE(
                        id=uuid4(),
                        project_id=project_id,
                        title=f"Historical Done Task {i}",
                        description="x" * 512,
                        status=TaskStatus.DONE.value,
                        priority=TaskPriority.MEDIUM.value,
                        dependencies=[],
                        created_at=base_time + timedelta(seconds=i),
                    )
                )
            active_1 = uuid4()
            session.add(
                BlackboardTaskDBE(
                    id=active_1,
                    project_id=project_id,
                    title="Active Task 1",
                    status=TaskStatus.IN_PROGRESS.value,
                    priority=TaskPriority.HIGH.value,
                    dependencies=[],
                    created_at=base_time + timedelta(minutes=5),
                )
            )
            session.add(
                BlackboardTaskDBE(
                    id=uuid4(),
                    project_id=project_id,
                    title="Active Task 2",
                    status=TaskStatus.IN_PROGRESS.value,
                    priority=TaskPriority.MEDIUM.value,
                    dependencies=[],
                    created_at=base_time + timedelta(minutes=6),
                )
            )
            session.add(
                BlackboardTaskDBE(
                    id=uuid4(),
                    project_id=project_id,
                    title="Blocked Task 1",
                    status=TaskStatus.BLOCKED.value,
                    priority=TaskPriority.HIGH.value,
                    dependencies=[str(active_1)],
                    created_at=base_time + timedelta(minutes=7),
                )
            )
            session.add(
                ActionApprovalDBE(
                    id=uuid4(),
                    project_id=project_id,
                    action_type="publish_post",
                    payload={"body": "Launch post"},
                    status=ApprovalStatus.PENDING.value,
                    created_at=base_time + timedelta(minutes=8),
                )
            )
            for i in range(45):
                session.add(
                    BlackboardArtifactDBE(
                        id=uuid4(),
                        project_id=project_id,
                        type=ArtifactType.RESEARCH.value,
                        title=f"Artifact #{i:02d}",
                        data={"blob": "y" * 2048, "idx": i},
                        created_at=base_time + timedelta(minutes=10, seconds=i),
                    )
                )
            await session.commit()

        executed_sql: List[str] = []

        def _record_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
            stmt_norm = " ".join(str(statement).split())
            if "SELECT" in stmt_norm.upper():
                executed_sql.append(stmt_norm)

        event.listen(async_engine.sync_engine, "before_cursor_execute", _record_sql)
        try:
            briefing = await engine.generate_briefing(project_id=project_id)
        finally:
            event.remove(async_engine.sync_engine, "before_cursor_execute", _record_sql)

        assert briefing["metrics"] == {
            "total_tasks": 38,
            "backlog": 0,
            "in_progress": 2,
            "review": 0,
            "done": 35,
            "blocked": 1,
            "pending_approvals": 1,
            "total_artifacts": 45,
        }
        assert len(briefing["active_tasks"]) == 2
        assert len(briefing["blocked_tasks"]) == 1
        assert len(briefing["pending_approvals"]) == 1
        assert [a["title"] for a in briefing["recent_artifacts"]] == [
            "Artifact #44",
            "Artifact #43",
            "Artifact #42",
            "Artifact #41",
            "Artifact #40",
        ]

        # SQL proof: every SELECT on blackboard_artifacts is either COUNT(...) or LIMIT-bounded
        artifact_selects = [s for s in executed_sql if "blackboard_artifacts" in s]
        assert len(artifact_selects) == 2, f"Unexpected artifact queries: {artifact_selects}"
        assert any("count(" in s.lower() for s in artifact_selects)
        assert any("limit" in s.lower() for s in artifact_selects)
        assert all(
            ("count(" in s.lower()) or ("limit" in s.lower())
            for s in artifact_selects
        ), f"Found unbounded artifact scan: {artifact_selects}"

        # SQL proof: tasks queries use GROUP BY for counts + filtered status queries (no full-table row hydration)
        task_selects = [s for s in executed_sql if "blackboard_tasks" in s]
        assert any("group by" in s.lower() for s in task_selects)
        assert all(
            ("group by" in s.lower()) or ("blackboard_tasks.status =" in s.lower())
            for s in task_selects
        ), f"Found unfiltered task scan: {task_selects}"
