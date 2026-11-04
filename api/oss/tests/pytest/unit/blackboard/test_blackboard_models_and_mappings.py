from uuid import uuid4
from datetime import datetime, timezone

from oss.src.core.blackboard.types import (
    ActionApprovalCreate,
    ActionApprovalResolve,
    ApprovalStatus,
    ArtifactType,
    BlackboardArtifactCreate,
    BlackboardTaskCreate,
    BlackboardTaskEdit,
    TaskPriority,
    TaskStatus,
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
from oss.src.dbs.postgres.blackboard.dbes import (
    ActionApprovalDBE,
    BlackboardArtifactDBE,
    BlackboardTaskDBE,
)


def test_blackboard_task_creation_and_mapping():
    project_id = uuid4()
    agent_id = uuid4()
    dep_id = uuid4()

    create_dto = BlackboardTaskCreate(
        title="Implement Stripe Checkout",
        description="Integrate webhook and checkout session",
        assignee_agent_id=agent_id,
        status=TaskStatus.IN_PROGRESS,
        priority=TaskPriority.HIGH,
        dependencies=[dep_id],
        step_id="step_42",
        commit_hash="abc1234",
    )

    dbe = task_dbe_from_create(project_id=project_id, dto=create_dto)

    assert dbe.project_id == project_id
    assert dbe.title == "Implement Stripe Checkout"
    assert dbe.description == "Integrate webhook and checkout session"
    assert dbe.assignee_agent_id == agent_id
    assert dbe.status == "in_progress"
    assert dbe.priority == "high"
    assert dbe.dependencies == [str(dep_id)]
    assert dbe.step_id == "step_42"
    assert dbe.commit_hash == "abc1234"

    # Simulate database-generated fields
    dbe.id = uuid4()
    dbe.created_at = datetime.now(timezone.utc)
    dbe.updated_at = None
    dbe.deleted_at = None
    dbe.created_by_id = None
    dbe.updated_by_id = None
    dbe.deleted_by_id = None

    task_dto = task_dto_from_dbe(dbe)
    assert task_dto.id == dbe.id
    assert task_dto.project_id == project_id
    assert task_dto.status == TaskStatus.IN_PROGRESS
    assert task_dto.priority == TaskPriority.HIGH
    assert task_dto.dependencies == [dep_id]

    # Test edit
    edit_dto = BlackboardTaskEdit(
        status=TaskStatus.DONE,
        commit_hash="def5678",
    )
    task_dbe_apply_edit(dbe=dbe, dto=edit_dto)
    assert dbe.status == "done"
    assert dbe.commit_hash == "def5678"
    assert dbe.updated_at is not None

    updated_dto = task_dto_from_dbe(dbe)
    assert updated_dto.status == TaskStatus.DONE
    assert updated_dto.commit_hash == "def5678"


def test_blackboard_artifact_creation_and_mapping():
    project_id = uuid4()
    task_id = uuid4()
    agent_id = uuid4()

    artifact_create = BlackboardArtifactCreate(
        task_id=task_id,
        agent_id=agent_id,
        type=ArtifactType.BUG_REPRODUCTION,
        title="401 Auth Header Missing",
        data={
            "endpoint": "/api/v1/checkout",
            "status_code": 401,
            "error": "Missing Bearer token",
        },
    )

    dbe = artifact_dbe_from_create(project_id=project_id, dto=artifact_create)

    assert dbe.project_id == project_id
    assert dbe.task_id == task_id
    assert dbe.agent_id == agent_id
    assert dbe.type == "bug_reproduction"
    assert dbe.title == "401 Auth Header Missing"
    assert dbe.data["status_code"] == 401

    dbe.id = uuid4()
    dbe.created_at = datetime.now(timezone.utc)
    dbe.updated_at = None
    dbe.deleted_at = None
    dbe.created_by_id = None
    dbe.updated_by_id = None
    dbe.deleted_by_id = None

    dto = artifact_dto_from_dbe(dbe)
    assert dto.id == dbe.id
    assert dto.type == ArtifactType.BUG_REPRODUCTION
    assert dto.data["endpoint"] == "/api/v1/checkout"


def test_blackboard_approval_creation_and_resolution():
    project_id = uuid4()
    agent_id = uuid4()

    approval_create = ActionApprovalCreate(
        agent_id=agent_id,
        action_type="deploy_production_fix",
        payload={
            "target": "fly.io",
            "version": "1.0.4",
            "diff_summary": "Patched JWT middleware",
        },
    )

    dbe = approval_dbe_from_create(project_id=project_id, dto=approval_create)

    assert dbe.project_id == project_id
    assert dbe.agent_id == agent_id
    assert dbe.action_type == "deploy_production_fix"
    assert dbe.status == "pending"
    assert dbe.payload["version"] == "1.0.4"

    dbe.id = uuid4()
    dbe.created_at = datetime.now(timezone.utc)
    dbe.updated_at = None
    dbe.deleted_at = None
    dbe.created_by_id = None
    dbe.updated_by_id = None
    dbe.deleted_by_id = None

    pending_dto = approval_dto_from_dbe(dbe)
    assert pending_dto.status == ApprovalStatus.PENDING

    # Founder resolves approval
    resolve_dto = ActionApprovalResolve(
        status=ApprovalStatus.APPROVED,
        founder_notes="Looks good, deploy immediately.",
    )
    approval_dbe_apply_resolve(dbe=dbe, dto=resolve_dto)

    assert dbe.status == "approved"
    assert dbe.founder_notes == "Looks good, deploy immediately."
    assert dbe.resolved_at is not None

    resolved_dto = approval_dto_from_dbe(dbe)
    assert resolved_dto.status == ApprovalStatus.APPROVED
    assert resolved_dto.founder_notes == "Looks good, deploy immediately."
