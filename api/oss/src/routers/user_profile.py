from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from oss.src.utils.caching import get_cache, set_cache, invalidate_cache
from oss.src.middlewares.auth import is_interactive_session

from oss.src.utils.common import APIRouter
from oss.src.models.api.user_models import User
from oss.src.models.api.user_models import UserUpdate
from oss.src.services import db_manager, user_service
from oss.src.core.memberships.service import get_memberships_service
from oss.src.core.accounts.service import PlatformAdminAccountsService
from oss.src.core.accounts.errors import (
    AdminError,
    AccountAuthDeletionError,
    AccountTombstoneError,
    AccountHasMembersError,
    AdminUserNotFoundError,
)


from oss.src.core.access.permissions.types import Permission
from oss.src.core.access.permissions.service import check_action_access
from oss.src.apis.fastapi.shared.personal import require_person_principal

from oss.src.dbs.postgres.shared.engine import get_transactions_engine
from oss.src.dbs.postgres.users.dbes import UserIdentityDBE
from oss.src.models.db_models import OrganizationDB, UserDB

router = APIRouter()

_accounts_service = PlatformAdminAccountsService()


@router.get("/", operation_id="fetch_user_profile")
async def user_profile(request: Request):
    require_person_principal(request)
    cache_key = {}

    user = await get_cache(
        project_id=request.state.project_id,
        user_id=request.state.user_id,
        namespace="user_profile",
        key=cache_key,
        model=User,
    )

    if user is not None:
        return user

    user = await db_manager.get_user_with_id(user_id=request.state.user_id)

    if user is None:
        raise HTTPException(
            status_code=400,
            detail="User not found. Please ensure that the user_id is specified correctly.",
        )

    # Fall back to created_at if no update has occurred
    updated_at = user.updated_at or user.created_at

    user = User(
        id=str(user.id),
        uid=str(user.uid),
        email=str(user.email),
        username=str(user.username),
        created_at=str(user.created_at) if user.created_at else None,
        updated_at=str(updated_at) if updated_at else None,
    )

    await set_cache(
        project_id=request.state.project_id,
        user_id=request.state.user_id,
        namespace="user_profile",
        key=cache_key,
        value=user,
    )

    return user


@router.put("/username", operation_id="update_user_username")
async def update_user_username(request: Request, payload: UserUpdate):
    require_person_principal(request)
    username = (payload.username or "").strip()
    if not username:
        raise HTTPException(status_code=400, detail="Username is required.")

    user = await db_manager.update_user_username(
        user_id=request.state.user_id,
        username=username,
    )

    await invalidate_cache(
        project_id=request.state.project_id,
        user_id=request.state.user_id,
        namespace="user_profile",
    )

    # Fall back to created_at if no update has occurred
    updated_at = user.updated_at or user.created_at

    return User(
        id=str(user.id),
        uid=str(user.uid),
        email=str(user.email),
        username=str(user.username),
        created_at=str(user.created_at) if user.created_at else None,
        updated_at=str(updated_at) if updated_at else None,
    )


@router.delete("/", operation_id="delete_user_account")
async def delete_user_account(request: Request):
    """Self-serve deletion of the caller's own account (EE only).

    Requires an interactive SuperTokens session. API keys and service tokens are
    rejected: this is an irreversible destructive action, so a leaked or embedded
    integration key must not be enough to delete the owning account.
    """
    require_person_principal(request)
    if not await is_interactive_session(request):
        raise HTTPException(
            status_code=403,
            detail="Account deletion requires an interactive login session.",
        )

    try:
        await _accounts_service.delete_own_account(user_id=request.state.user_id)
    except AccountHasMembersError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            },
        )
    except AdminUserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
    except AccountAuthDeletionError as exc:
        raise HTTPException(status_code=502, detail=exc.message)
    except AccountTombstoneError as exc:
        raise HTTPException(status_code=503, detail=exc.message)
    except AdminError as exc:
        raise HTTPException(status_code=400, detail=exc.message)

    await invalidate_cache(
        project_id=request.state.project_id,
        user_id=request.state.user_id,
        namespace="user_profile",
    )

    return JSONResponse({"detail": "Account deleted"}, status_code=200)


@router.post("/reset-password", operation_id="reset_user_password")
async def reset_user_password(request: Request, user_id: str):
    require_person_principal(request)
    has_permission = await check_action_access(
        user_uid=request.state.user_id,
        project_id=request.state.project_id,
        permission=Permission.RESET_PASSWORD,
    )
    if not has_permission:
        error_msg = "You do not have access to perform this action. Please contact your organization admin."
        return JSONResponse(
            {"detail": error_msg},
            status_code=403,
        )

    # The permission is checked on this project, so the target must be one of its
    # members, as the membership resolver decides it.
    try:
        is_member = await get_memberships_service().is_member(
            user_id=UUID(str(user_id)),
            project_id=UUID(str(request.state.project_id)),
        )
    except ValueError:
        is_member = False
    if not is_member:
        return JSONResponse(
            {"detail": "User not found in this project."},
            status_code=404,
        )

    project = await db_manager.get_project_by_id(request.state.project_id)
    owner = await db_manager.get_organization_owner(str(project.organization_id))
    if owner and str(owner.id) == str(user_id):
        return JSONResponse(
            {"detail": "The organization owner's password cannot be reset this way."},
            status_code=403,
        )

    user_password = await user_service.generate_user_password_reset_link(
        user_id=user_id,
        admin_user_id=request.state.user_id,
    )
    return user_password


_CLIENT_SYNC_PROVIDER_MAP = {
    "email": "email:password",
    "google": "social:google",
    "github": "social:github",
}


class ClientProfileSyncRequest(BaseModel):
    name: Optional[str] = None
    provider: Optional[str] = None
    device_id: Optional[str] = None
    app_version: Optional[str] = None
    os: Optional[str] = None
    arch: Optional[str] = None


@router.post("/client-sync", operation_id="sync_client_profile")
async def sync_client_profile(request: Request, payload: ClientProfileSyncRequest):
    require_person_principal(request)

    user_uuid = UUID(str(request.state.user_id))
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()

    clean_name = (payload.name or "").strip()[:100] or None
    clean_provider = (payload.provider or "").strip().lower() or None
    clean_device_id = (payload.device_id or "").strip()[:128] or None
    clean_version = (payload.app_version or "").strip()[:48] or None
    clean_os = (payload.os or "").strip()[:32] or None
    clean_arch = (payload.arch or "").strip()[:32] or None

    engine = get_transactions_engine()
    async with engine.session() as session:
        user_res = await session.execute(select(UserDB).filter_by(id=user_uuid))
        user = user_res.scalars().first()
        if user is None:
            raise HTTPException(status_code=404, detail="User not found.")

        user.updated_at = now_utc
        email_prefix = (user.email or "").split("@")[0].strip()
        if clean_name and (
            not user.username
            or user.username == "agenta"
            or user.username == email_prefix
        ):
            user.username = clean_name

        mapped_method = _CLIENT_SYNC_PROVIDER_MAP.get(clean_provider or "")
        if mapped_method and user.email and "@" in user.email:
            existing_id_res = await session.execute(
                select(UserIdentityDBE).filter_by(user_id=user.id, method=mapped_method)
            )
            if existing_id_res.scalars().first() is None:
                subject_taken_res = await session.execute(
                    select(UserIdentityDBE).filter_by(
                        method=mapped_method, subject=user.email
                    )
                )
                if subject_taken_res.scalars().first() is None:
                    domain = user.email.rsplit("@", 1)[-1].strip().lower() or None
                    session.add(
                        UserIdentityDBE(
                            user_id=user.id,
                            method=mapped_method,
                            subject=user.email,
                            domain=domain,
                            created_by_id=user.id,
                            updated_by_id=user.id,
                        )
                    )

        org_res = await session.execute(
            select(OrganizationDB)
            .where(
                OrganizationDB.owner_id == user.id,
                OrganizationDB.deleted_at.is_(None),
            )
            .order_by(OrganizationDB.created_at.asc())
        )
        org = org_res.scalars().first()
        org_id_str: Optional[str] = None
        if org is not None:
            org_id_str = str(org.id)
            existing_meta = dict(org.meta) if isinstance(org.meta, dict) else {}
            prev_client = (
                dict(existing_meta.get("crbn_client"))
                if isinstance(existing_meta.get("crbn_client"), dict)
                else {}
            )
            prev_providers = (
                set(prev_client.get("providers"))
                if isinstance(prev_client.get("providers"), list)
                else set()
            )
            if clean_provider:
                prev_providers.add(clean_provider)

            existing_meta["crbn_client"] = {
                "full_name": clean_name or prev_client.get("full_name") or user.username,
                "device_id": clean_device_id or prev_client.get("device_id"),
                "app_version": clean_version or prev_client.get("app_version"),
                "os": clean_os or prev_client.get("os"),
                "arch": clean_arch or prev_client.get("arch"),
                "providers": sorted(p for p in prev_providers if isinstance(p, str) and p),
                "first_seen_at": prev_client.get("first_seen_at") or now_iso,
                "last_login_at": now_iso,
                "sync_count": int(prev_client.get("sync_count") or 0) + 1,
            }
            org.meta = existing_meta
            org.updated_at = now_utc
            flag_modified(org, "meta")

        await session.commit()
        await session.refresh(user)

    await invalidate_cache(
        project_id=request.state.project_id,
        user_id=request.state.user_id,
        namespace="user_profile",
    )

    return {
        "ok": True,
        "id": str(user.id),
        "uid": str(user.uid),
        "email": str(user.email),
        "username": str(user.username),
        "organization_id": org_id_str,
    }
