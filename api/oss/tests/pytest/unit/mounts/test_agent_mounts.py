from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from oss.src.core.mounts.dtos import Mount, MountCreate, MountFileSeed, MountQuery
from oss.src.core.mounts.service import (
    MountsService,
    mint_agent_id,
    mint_agent_slug,
    mint_project_mount_slug,
)
from oss.src.core.mounts.types import (
    MountArtifactIdInvalid,
    MountArtifactNotFound,
    MountSlugReserved,
)
from oss.src.utils.env import _parse_agent_mount_scope_env, env


class InMemoryMountsDAO:
    def __init__(self):
        self.mounts = {}
        self.upsert_calls = 0
        self.fetch_by_slug_calls = 0

    async def upsert_mount(self, *, project_id, user_id, mount_create):
        self.upsert_calls += 1
        key = (project_id, mount_create.slug)
        if key not in self.mounts:
            self.mounts[key] = self._mount(project_id, mount_create)
        else:
            self.mounts[key] = self.mounts[key].model_copy(
                update={"deleted_at": None, "deleted_by_id": None}
            )
        return self.mounts[key]

    async def fetch_mount(self, *, project_id, mount_id):
        return next(
            (
                mount
                for (mount_project_id, _), mount in self.mounts.items()
                if mount_project_id == project_id and mount.id == mount_id
            ),
            None,
        )

    async def fetch_mount_by_slug(self, *, project_id, slug):
        self.fetch_by_slug_calls += 1
        mount = self.mounts.get((project_id, slug))
        return mount if mount and mount.deleted_at is None else None

    async def archive_mount(self, *, project_id, user_id, mount_id):
        for key, mount in self.mounts.items():
            if mount.project_id == project_id and mount.id == mount_id:
                archived = mount.model_copy(
                    update={
                        "deleted_at": datetime.now(UTC),
                        "deleted_by_id": user_id,
                    }
                )
                self.mounts[key] = archived
                return archived
        return None

    async def query_mounts(self, *, project_id, mount_query=None, windowing=None):
        results = [
            mount
            for (mount_project_id, _), mount in self.mounts.items()
            if mount_project_id == project_id
        ]
        if mount_query:
            if not mount_query.include_archived:
                results = [m for m in results if m.deleted_at is None]
            if mount_query.session_id is not None:
                results = [m for m in results if m.session_id == mount_query.session_id]
            if mount_query.agent_id is not None:
                results = [m for m in results if m.agent_id == mount_query.agent_id]
        else:
            results = [m for m in results if m.deleted_at is None]
        return results

    @staticmethod
    def _mount(project_id, mount_create):
        mount_id = uuid4()
        return Mount(
            id=mount_id,
            project_id=project_id,
            storage_prefix=f"mounts/{project_id}/{mount_id}",
            slug=mount_create.slug,
            name=mount_create.name,
            session_id=mount_create.session_id,
            agent_id=mount_create.agent_id,
        )


@pytest.fixture
def mount_context():
    dao = InMemoryMountsDAO()
    return MountsService(mounts_dao=dao), dao, uuid4(), uuid4()


def test_agent_slug_is_canonical_and_slugifies_name():
    artifact_id = "A0B1C2D3-E4F5-4678-9ABC-DEF012345678"
    slug = mint_agent_slug(artifact_id=artifact_id, name="My Files")
    assert slug == "__ag__agent__a0b1c2d3-e4f5-4678-9abc-def012345678__my-files"
    assert UUID(slug.removeprefix("__ag__agent__").split("__", 1)[0]) == UUID(
        artifact_id
    )


def test_non_uuid_artifact_id_raises_typed_exception():
    with pytest.raises(MountArtifactIdInvalid):
        mint_agent_slug(artifact_id="not-a-uuid", name="default")


@pytest.mark.asyncio
async def test_agent_mount_upsert_is_idempotent(mount_context):
    service, dao, project_id, user_id = mount_context
    artifact_id = str(uuid4())
    first = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=artifact_id
    )
    second = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=artifact_id
    )
    assert first.id == second.id
    assert first.session_id is None
    assert first.agent_id == mint_agent_id(artifact_id=artifact_id)
    assert dao.upsert_calls == 2
    assert len(dao.mounts) == 1


@pytest.mark.asyncio
async def test_sign_and_query_derivations_are_byte_identical(mount_context):
    service, _, project_id, user_id = mount_context
    artifact_id = "A0B1C2D3-E4F5-4678-9ABC-DEF012345678"
    signed = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=artifact_id
    )
    queried = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=artifact_id.lower()
    )
    assert queried is not None
    assert queried.id == signed.id
    assert queried.slug == signed.slug


@pytest.mark.asyncio
async def test_agent_mount_name_is_symmetric_between_sign_and_query(mount_context):
    service, _, project_id, user_id = mount_context
    artifact_id = str(uuid4())
    signed = await service.get_or_create_agent_mount(
        project_id=project_id,
        user_id=user_id,
        artifact_id=artifact_id,
        name="notes",
    )

    notes = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=artifact_id, name="notes"
    )
    default = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=artifact_id
    )

    assert notes is not None
    assert notes.id == signed.id
    assert default is None


@pytest.mark.asyncio
async def test_archived_agent_mount_is_absent_until_signed_again(mount_context):
    service, _, project_id, user_id = mount_context
    artifact_id = str(uuid4())
    signed = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=artifact_id
    )

    await service.archive_mount(
        project_id=project_id, user_id=user_id, mount_id=signed.id
    )
    assert (
        await service.fetch_agent_mount(project_id=project_id, artifact_id=artifact_id)
        is None
    )

    resigned = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=artifact_id
    )
    queried = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=artifact_id
    )

    assert resigned.id == signed.id
    assert queried is not None
    assert queried.id == signed.id


@pytest.mark.asyncio
async def test_agent_query_returns_empty_without_creating(mount_context):
    service, dao, project_id, _ = mount_context
    mount = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=str(uuid4())
    )
    assert mount is None
    assert dao.fetch_by_slug_calls == 1
    assert dao.upsert_calls == 0
    assert dao.mounts == {}


@pytest.mark.asyncio
async def test_create_rejects_forged_agent_slug(mount_context):
    service, _, project_id, user_id = mount_context
    with pytest.raises(MountSlugReserved):
        await service.create_mount(
            project_id=project_id,
            user_id=user_id,
            mount_create=MountCreate(
                slug=f"__ag__agent__{uuid4()}__default", name="forged"
            ),
        )


# --- Artifact verification (workflows_service wired) ------------------------ #


class FakeStaticCatalog:
    def __init__(self, static_ids):
        self.static_ids = set(static_ids)

    def is_static_id(self, entity_id):
        return entity_id in self.static_ids


class FakeWorkflowsService:
    def __init__(self, *, known_ids=(), static_ids=(), meta_by_id=None):
        self.known_ids = {UUID(str(k)) for k in known_ids}
        self.meta_by_id = {UUID(str(k)): v for k, v in (meta_by_id or {}).items()}
        self.static_catalog = (
            FakeStaticCatalog({UUID(str(s)) for s in static_ids})
            if static_ids
            else None
        )
        self.fetch_calls = 0

    async def fetch_workflow(self, *, project_id, workflow_ref, include_archived=True):
        self.fetch_calls += 1
        if workflow_ref.id not in self.known_ids:
            return None
        return SimpleNamespace(
            id=workflow_ref.id,
            meta=self.meta_by_id.get(workflow_ref.id),
        )


@pytest.mark.asyncio
async def test_sign_verifies_artifact_exists():
    dao = InMemoryMountsDAO()
    artifact_id = str(uuid4())
    workflows = FakeWorkflowsService(known_ids=[artifact_id])
    service = MountsService(mounts_dao=dao, workflows_service=workflows)

    mount = await service.get_or_create_agent_mount(
        project_id=uuid4(), user_id=uuid4(), artifact_id=artifact_id
    )

    assert mount is not None
    assert workflows.fetch_calls == 1


@pytest.mark.asyncio
async def test_sign_rejects_unknown_artifact_without_creating():
    dao = InMemoryMountsDAO()
    workflows = FakeWorkflowsService()
    service = MountsService(mounts_dao=dao, workflows_service=workflows)

    with pytest.raises(MountArtifactNotFound):
        await service.get_or_create_agent_mount(
            project_id=uuid4(), user_id=uuid4(), artifact_id=str(uuid4())
        )

    assert dao.upsert_calls == 0
    assert dao.mounts == {}


@pytest.mark.asyncio
async def test_sign_accepts_static_catalog_artifact_without_db_lookup():
    dao = InMemoryMountsDAO()
    artifact_id = str(uuid4())
    workflows = FakeWorkflowsService(static_ids=[artifact_id])
    service = MountsService(mounts_dao=dao, workflows_service=workflows)

    mount = await service.get_or_create_agent_mount(
        project_id=uuid4(), user_id=uuid4(), artifact_id=artifact_id
    )

    assert mount is not None
    assert workflows.fetch_calls == 0


# --- agent_id column (session_id/agent_id symmetry, WP6) -------------------- #


@pytest.mark.asyncio
async def test_new_agent_mount_has_agent_id_matching_slug_segment(mount_context):
    """The populate site (get_or_create_agent_mount): agent_id is the same
    canonical id minted into the slug's `__ag__agent__<id>__...` segment."""
    service, _, project_id, user_id = mount_context
    artifact_id = "A0B1C2D3-E4F5-4678-9ABC-DEF012345678"

    mount = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=artifact_id
    )

    slug_id_segment = mount.slug.removeprefix("__ag__agent__").split("__", 1)[0]
    assert mount.agent_id == slug_id_segment
    assert mount.agent_id == "a0b1c2d3-e4f5-4678-9abc-def012345678"


@pytest.mark.asyncio
async def test_session_mount_leaves_agent_id_null(mount_context):
    """Session mounts stay agent_id-null — only agent mounts populate it."""
    service, _, project_id, user_id = mount_context

    mount = await service.get_or_create_session_mount(
        project_id=project_id, user_id=user_id, session_id="sess-1"
    )

    assert mount.session_id is not None
    assert mount.agent_id is None


@pytest.mark.asyncio
async def test_query_mounts_filters_by_agent_id(mount_context):
    """The mount query DTO/filter mirrors session_id: query mounts for agent X."""
    service, dao, project_id, user_id = mount_context
    artifact_a = str(uuid4())
    artifact_b = str(uuid4())

    mount_a = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=artifact_a
    )
    await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=artifact_b
    )
    await service.get_or_create_session_mount(
        project_id=project_id, user_id=user_id, session_id="sess-1"
    )

    results = await service.query_mounts(
        project_id=project_id,
        mount_query=MountQuery(agent_id=mint_agent_id(artifact_id=artifact_a)),
    )

    assert len(results) == 1
    assert results[0].id == mount_a.id
    assert results[0].agent_id == mint_agent_id(artifact_id=artifact_a)


# --- Shared project workspace mounts (Phase 1) ------------------------------ #


def test_project_mount_slug_is_canonical_and_reserved():
    assert mint_project_mount_slug(name="My Files") == "__ag__project__my-files"
    assert mint_project_mount_slug(name="default") == "__ag__project__default"


@pytest.mark.asyncio
async def test_create_rejects_forged_project_mount_slug(mount_context):
    service, _, project_id, user_id = mount_context
    with pytest.raises(MountSlugReserved):
        await service.create_mount(
            project_id=project_id,
            user_id=user_id,
            mount_create=MountCreate(slug="__ag__project__default", name="forged"),
        )


def test_parse_agent_mount_scope_env_validates_values(monkeypatch):
    monkeypatch.delenv("AGENTA_MOUNTS_AGENT_MOUNT_SCOPE", raising=False)
    assert _parse_agent_mount_scope_env("AGENTA_MOUNTS_AGENT_MOUNT_SCOPE") == "agent"

    monkeypatch.setenv("AGENTA_MOUNTS_AGENT_MOUNT_SCOPE", "  PROJECT ")
    assert _parse_agent_mount_scope_env("AGENTA_MOUNTS_AGENT_MOUNT_SCOPE") == "project"

    monkeypatch.setenv("AGENTA_MOUNTS_AGENT_MOUNT_SCOPE", "invalid")
    with pytest.raises(ValueError, match="AGENTA_MOUNTS_AGENT_MOUNT_SCOPE"):
        _parse_agent_mount_scope_env("AGENTA_MOUNTS_AGENT_MOUNT_SCOPE")


@pytest.mark.asyncio
async def test_workflows_with_project_meta_share_single_mount():
    dao = InMemoryMountsDAO()
    project_id = uuid4()
    user_id = uuid4()
    wf_ops = str(uuid4())
    wf_growth = str(uuid4())
    workflows = FakeWorkflowsService(
        known_ids=[wf_ops, wf_growth],
        meta_by_id={
            wf_ops: {"mount_scope": "project"},
            wf_growth: {"crbn": {"department": "growth"}},
        },
    )
    service = MountsService(mounts_dao=dao, workflows_service=workflows)

    mount_ops = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=wf_ops
    )
    mount_growth = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=wf_growth
    )
    queried_ops = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=wf_ops
    )
    queried_growth = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=wf_growth
    )

    assert mount_ops.id == mount_growth.id
    assert mount_ops.slug == "__ag__project__default"
    assert mount_ops.agent_id is None
    assert mount_ops.session_id is None
    assert queried_ops is not None and queried_ops.id == mount_ops.id
    assert queried_growth is not None and queried_growth.id == mount_ops.id
    assert len(dao.mounts) == 1


@pytest.mark.asyncio
async def test_plain_workflow_joins_existing_project_mount():
    dao = InMemoryMountsDAO()
    project_id = uuid4()
    user_id = uuid4()
    wf_shared = str(uuid4())
    wf_plain = str(uuid4())
    workflows = FakeWorkflowsService(
        known_ids=[wf_shared, wf_plain],
        meta_by_id={wf_shared: {"mount_scope": "project"}},
    )
    service = MountsService(mounts_dao=dao, workflows_service=workflows)

    shared_mount = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=wf_shared
    )
    queried_before_sign = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=wf_plain
    )
    signed_plain = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=wf_plain
    )

    assert queried_before_sign is not None
    assert queried_before_sign.id == shared_mount.id
    assert signed_plain.id == shared_mount.id
    assert len(dao.mounts) == 1


@pytest.mark.asyncio
async def test_shared_project_mounts_stay_isolated_across_projects():
    dao = InMemoryMountsDAO()
    project_a = uuid4()
    project_b = uuid4()
    user_id = uuid4()
    wf_a = str(uuid4())
    wf_b = str(uuid4())
    workflows = FakeWorkflowsService(
        known_ids=[wf_a, wf_b],
        meta_by_id={
            wf_a: {"mount_scope": "project"},
            wf_b: {"mount_scope": "project"},
        },
    )
    service = MountsService(mounts_dao=dao, workflows_service=workflows)

    mount_a = await service.get_or_create_agent_mount(
        project_id=project_a, user_id=user_id, artifact_id=wf_a
    )
    mount_b = await service.get_or_create_agent_mount(
        project_id=project_b, user_id=user_id, artifact_id=wf_b
    )

    assert mount_a.id != mount_b.id
    assert mount_a.storage_prefix != mount_b.storage_prefix


@pytest.mark.asyncio
async def test_fetch_agent_mount_unknown_artifact_returns_none_when_project_mount_exists():
    dao = InMemoryMountsDAO()
    project_id = uuid4()
    user_id = uuid4()
    wf_shared = str(uuid4())
    workflows = FakeWorkflowsService(
        known_ids=[wf_shared],
        meta_by_id={wf_shared: {"mount_scope": "project"}},
    )
    service = MountsService(mounts_dao=dao, workflows_service=workflows)

    await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=wf_shared
    )
    unknown = await service.fetch_agent_mount(
        project_id=project_id, artifact_id=str(uuid4())
    )

    assert unknown is None


@pytest.mark.asyncio
async def test_env_agent_mount_scope_project_shares_without_workflow_meta(monkeypatch):
    monkeypatch.setattr(env.mounts, "agent_mount_scope", "project")
    dao = InMemoryMountsDAO()
    project_id = uuid4()
    user_id = uuid4()
    wf_a = str(uuid4())
    wf_b = str(uuid4())
    workflows = FakeWorkflowsService(known_ids=[wf_a, wf_b])
    service = MountsService(mounts_dao=dao, workflows_service=workflows)

    mount_a = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=wf_a
    )
    mount_b = await service.get_or_create_agent_mount(
        project_id=project_id, user_id=user_id, artifact_id=wf_b
    )

    assert mount_a.id == mount_b.id
    assert mount_a.slug == "__ag__project__default"
    assert len(dao.mounts) == 1


@pytest.mark.asyncio
async def test_materialize_entries_locks_by_shared_project_mount_slug():
    dao = InMemoryMountsDAO()
    project_id = uuid4()
    user_id = uuid4()
    wf_a = uuid4()
    wf_b = uuid4()
    workflows = FakeWorkflowsService(
        known_ids=[wf_a, wf_b],
        meta_by_id={
            wf_a: {"mount_scope": "project"},
            wf_b: {"mount_scope": "project"},
        },
    )

    class _RecordingLock:
        def __init__(self):
            self.keys: list[str] = []

        async def set(self, key, token, nx=True, ex=30):
            self.keys.append(key)
            return True

        async def eval(self, *args):
            return 1

    class _FakeStore:
        async def list_objects_v2(self, *, bucket, prefix):
            return []

        async def put_object_if_absent(self, *, bucket, key, body):
            return True

    lock = _RecordingLock()
    service = MountsService(
        mounts_dao=dao,
        mounts_store=_FakeStore(),
        bucket="agenta-mounts",
        workflows_service=workflows,
        lock_engine=lock,
    )

    res_a = await service.materialize_entries_if_absent(
        project_id=project_id,
        user_id=user_id,
        workflow_id=wf_a,
        directories=[],
        files=[MountFileSeed(path="COMPANY.md", content=b"hello")],
    )
    res_b = await service.materialize_entries_if_absent(
        project_id=project_id,
        user_id=user_id,
        workflow_id=wf_b,
        directories=[],
        files=[MountFileSeed(path="COMPANY.md", content=b"hello")],
    )

    expected_key = f"agenta:mount:materialize:{project_id}:__ag__project__default"
    assert lock.keys == [expected_key, expected_key]
    assert res_a.mount_id == res_b.mount_id
