import hashlib
import html
import hmac
import re
import secrets
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

import httpx
import orjson
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from supertokens_python.recipe.session.asyncio import get_session
from supertokens_python.asyncio import get_user as get_supertokens_user_by_id

from oss.src.dbs.redis.shared.engine import get_cache_engine
from oss.src.utils.env import env
from oss.src.utils.logging import get_module_logger

from oss.src.apis.fastapi.auth.models import DiscoverRequest, DiscoverResponse
from oss.src.core.auth.service import AuthService
from oss.src.services import db_manager

from ee.src.dbs.postgres.organizations.dao import OrganizationProvidersDAO


auth_router = APIRouter()
auth_service = AuthService()
log = get_module_logger(__name__)


class SessionIdentitiesUpdate(BaseModel):
    session_identities: list[str]


@auth_router.post(
    "/discover",
    response_model=DiscoverResponse,
    operation_id="discover_access",
)
async def discover(request: DiscoverRequest):
    """
    Discover authentication methods available for a given email.

    This endpoint does NOT reveal:
    - Organization names
    - User existence (optionally - currently does for UX)
    - Detailed policy information

    Returns minimal information needed for authentication flow.
    """
    try:
        return await auth_service.discover(request.email)
    except Exception as e:
        log.error("[DISCOVERY]", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@auth_router.get("/access", operation_id="check_organization_access")
async def check_organization_access(request: Request, organization_id: str):
    """
    Check if the current session satisfies the organization's auth policy.

    Returns 200 when access is allowed, 403 with AUTH_UPGRADE_REQUIRED when not.
    """
    try:
        session = await get_session(request)  # type: ignore
    except Exception:
        raise HTTPException(status_code=401, detail="Unauthorized")

    payload = session.get_access_token_payload() if session else {}
    session_identities = payload.get("session_identities") or []
    user_identities = payload.get("user_identities", [])

    try:
        user_uid = session.get_user_id()

        # Get SuperTokens user info to extract email
        # This handles AUTH_UPGRADE case where user has multiple ST UIDs
        user_info = await get_supertokens_user_by_id(user_uid)
        if not user_info or not user_info.emails:
            log.warning(
                "[AUTH] [ACCESS] SuperTokens user has no email user_id=%s organization_id=%s",
                user_uid,
                organization_id,
            )
            raise HTTPException(status_code=401, detail="Unauthorized")

        user_email = user_info.emails[0]

        # Look up internal user by email (not UID) to handle AUTH_UPGRADE
        user = await db_manager.get_user_with_email(email=user_email)
        if not user:
            log.warning(
                "[AUTH] [ACCESS] user not found email=%s organization_id=%s session_identities=%s",
                user_email,
                organization_id,
                session_identities,
            )
            raise HTTPException(status_code=401, detail="Unauthorized")

        user_id = UUID(str(user.id))
        org_id = UUID(organization_id)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid organization_id")

    policy_error = await auth_service.check_organization_access(
        user_id, org_id, session_identities
    )

    if policy_error and policy_error.get("error") in {
        "AUTH_UPGRADE_REQUIRED",
        "AUTH_SSO_DENIED",
        "AUTH_DOMAIN_DENIED",
    }:
        detail = {
            "error": policy_error.get("error"),
            "message": policy_error.get("message"),
            "required_methods": policy_error.get("required_methods", []),
            "session_identities": session_identities,
            "user_identities": user_identities,
            "sso_providers": policy_error.get("sso_providers", []),
            "current_domain": policy_error.get("current_domain"),
            "allowed_domains": policy_error.get("allowed_domains", []),
        }
        raise HTTPException(status_code=403, detail=detail)

    return {"ok": True}


@auth_router.patch("/session/identities", operation_id="update_session_identities")
async def update_session_identities(request: Request, payload: SessionIdentitiesUpdate):
    try:
        session = await get_session(request)  # type: ignore
    except Exception:
        raise HTTPException(status_code=401, detail="Unauthorized")

    # Only the sign-in callbacks record identities; the payload is ignored.
    access_payload = session.get_access_token_payload() if session else {}
    current = access_payload.get("session_identities") or []
    return {"session_identities": current, "previous": current}


@auth_router.get(
    "/sso/callback/{organization_slug}/{provider_slug}",
    operation_id="sso_callback_redirect",
)
async def sso_callback_redirect(
    organization_slug: str, provider_slug: str, request: Request
):
    """
    Custom SSO callback endpoint that redirects to SuperTokens.

    This endpoint:
    1. Accepts clean URL path: /auth/sso/callback/{organization_slug}/{provider_slug}
    2. Validates the organization and provider exist
    3. Builds SuperTokens thirdPartyId: sso:{organization_slug}:{provider_slug}
    4. Redirects to SuperTokens callback: /auth/callback/{thirdPartyId}

    SuperTokens then handles:
    1. Exchange code for tokens (using our dynamic provider config)
    2. Get user info
    3. Call our sign_in_up override (creates user_identity, adds user_identities to session)
    4. Redirect to frontend with session cookie
    """
    try:
        # Validate organization exists
        organization = await db_manager.get_organization_by_slug(organization_slug)
        if not organization:
            raise HTTPException(
                status_code=404,
                detail=f"Organization '{organization_slug}' not found",
            )

        # Validate provider exists and is active
        providers_dao = OrganizationProvidersDAO()
        provider = await providers_dao.get_by_slug(
            slug=provider_slug, organization_id=str(organization.id)
        )

        if not provider:
            raise HTTPException(
                status_code=404,
                detail=f"SSO provider '{provider_slug}' not found for organization '{organization_slug}'",
            )

        if not (provider.flags and provider.flags.get("is_active")):
            raise HTTPException(
                status_code=400,
                detail=f"SSO provider '{provider_slug}' is not active",
            )

        # Build thirdPartyId and redirect to SuperTokens callback
        third_party_id = f"sso:{organization.slug}:{provider.slug}"

        # Get the original query parameters from the IdP callback (code, state, etc.)
        # SuperTokens expects them at /auth/callback/{thirdPartyId}?code=...&state=...
        query_params = request.query_params

        # Build SuperTokens callback URL with query params
        supertokens_callback_url = f"/auth/callback/{third_party_id}"
        if query_params:
            query_string = "&".join(f"{k}={v}" for k, v in query_params.items())
            supertokens_callback_url = f"{supertokens_callback_url}?{query_string}"

        return RedirectResponse(url=supertokens_callback_url, status_code=302)

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# Note: Final SSO callback is handled by SuperTokens at /auth/callback/{thirdPartyId}
# After our custom endpoint redirects to it with the code and state parameters


_DESKTOP_OAUTH_TTL_SEC = 600
_DESKTOP_EXCHANGE_TTL_SEC = 60
_ALLOWED_DESKTOP_PROVIDERS = frozenset({"google", "github"})
_HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_STATE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~-]{16,256}$")


class DesktopOAuthStartRequest(BaseModel):
    provider: str
    client_nonce_hash: str
    local_callback_url: Optional[str] = None
    local_state: Optional[str] = None


class DesktopOAuthExchangeRequest(BaseModel):
    client_nonce: str
    ticket: Optional[str] = None
    poll_id: Optional[str] = None


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _desktop_state_key(state_hash: str) -> str:
    return f"crbn:desktop_oauth:state:{state_hash}"


def _desktop_poll_key(poll_hash: str) -> str:
    return f"crbn:desktop_oauth:poll:{poll_hash}"


def _desktop_ticket_key(ticket_hash: str) -> str:
    return f"crbn:desktop_oauth:ticket:{ticket_hash}"


def _desktop_cloud_callback_url(provider: str) -> str:
    base = (env.agenta.api_url or "http://localhost/api").rstrip("/")
    return f"{base}/auth/desktop/callback/{provider}"


def _validate_loopback_callback_url(raw_url: Optional[str]) -> Optional[str]:
    if raw_url is None:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid local_callback_url")

    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or port is None
        or port < 1
        or port > 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not parsed.path.startswith("/api/auth/oauth/")
    ):
        raise HTTPException(status_code=400, detail="Untrusted local_callback_url")

    return cleaned


def _append_query_params(base_url: str, extra: dict[str, str]) -> str:
    parsed = urlsplit(base_url)
    query_dict = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query_dict.update(extra)
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode(query_dict),
            parsed.fragment,
        )
    )


async def _cache_set_json(key: str, payload: dict[str, Any], ttl_sec: int) -> None:
    cache = get_cache_engine()
    await cache.set(key, orjson.dumps(payload), ex=ttl_sec)


async def _cache_get_json(key: str) -> Optional[dict[str, Any]]:
    cache = get_cache_engine()
    raw = await cache.get(key)
    if not raw:
        return None
    data = orjson.loads(raw)
    return data if isinstance(data, dict) else None


async def _atomic_cache_pop(key: str) -> Optional[dict[str, Any]]:
    cache = get_cache_engine()
    getdel_fn = getattr(cache, "getdel", None)
    if callable(getdel_fn):
        raw = await getdel_fn(key)
    else:
        raw = await cache.get(key)
        if raw is not None:
            await cache.delete(key)
    if not raw:
        return None
    data = orjson.loads(raw)
    return data if isinstance(data, dict) else None


def _render_desktop_html(
    title: str,
    heading: str,
    message: str,
    *,
    is_error: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    safe_title = html.escape(title)
    safe_heading = html.escape(heading)
    safe_message = html.escape(message)
    heading_color = "#b91c1c" if is_error else "#22251e"
    doc = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{safe_title}</title>"
        "<style>body{margin:0;min-height:100vh;display:flex;align-items:center;"
        "justify-content:center;background:#faf8f2;color:#22251e;"
        "font-family:-apple-system,BlinkMacSystemFont,sans-serif}"
        ".card{max-width:400px;padding:32px;border-radius:20px;background:#eae6dc;"
        "text-align:center}"
        f"h1{{margin:0 0 8px;font-size:21px;font-weight:600;color:{heading_color}}}"
        "p{margin:0;font-size:14px;color:#4c5243;line-height:1.5}</style></head>"
        f"<body><div class='card'><h1>{safe_heading}</h1><p>{safe_message}</p></div></body></html>"
    )
    return HTMLResponse(
        content=doc,
        status_code=status_code,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        },
    )


@auth_router.post(
    "/desktop/start",
    operation_id="desktop_oauth_start",
)
async def desktop_oauth_start(payload: DesktopOAuthStartRequest, request: Request):
    provider = (payload.provider or "").strip().lower()
    if provider not in _ALLOWED_DESKTOP_PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Unsupported OAuth provider: {provider}")

    nonce_hash = (payload.client_nonce_hash or "").strip().lower()
    if not _HEX_SHA256_RE.match(nonce_hash):
        raise HTTPException(status_code=400, detail="Invalid client_nonce_hash")

    local_callback_url = _validate_loopback_callback_url(payload.local_callback_url)
    local_state: Optional[str] = None
    if payload.local_state is not None:
        candidate_state = payload.local_state.strip()
        if candidate_state:
            if not _SAFE_STATE_TOKEN_RE.match(candidate_state):
                raise HTTPException(status_code=400, detail="Invalid local_state")
            local_state = candidate_state

    cloud_callback_url = _desktop_cloud_callback_url(provider)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=request.app),
        base_url="http://127.0.0.1:8000",
    ) as client:
        st_res = await client.get(
            "/auth/authorisationurl",
            params={
                "thirdPartyId": provider,
                "redirectURIOnProviderDashboard": cloud_callback_url,
            },
            headers={"rid": "thirdparty"},
        )

    if st_res.status_code != 200:
        raise HTTPException(
            status_code=503,
            detail=f"{provider} OAuth is not configured on the authentication server.",
        )

    st_data = st_res.json()
    raw_auth_url = st_data.get("urlWithQueryParams")
    if st_data.get("status") != "OK" or not isinstance(raw_auth_url, str) or not raw_auth_url:
        raise HTTPException(
            status_code=503,
            detail=f"{provider} OAuth is not enabled on the authentication server.",
        )

    relay_state = secrets.token_urlsafe(32)
    poll_id = secrets.token_urlsafe(32)
    state_hash = _sha256_hex(relay_state)
    poll_hash = _sha256_hex(poll_id)

    authorize_url = _append_query_params(raw_auth_url, {"state": relay_state})

    await _cache_set_json(
        _desktop_state_key(state_hash),
        {
            "provider": provider,
            "pkce_code_verifier": st_data.get("pkceCodeVerifier") or "",
            "cloud_callback_url": cloud_callback_url,
            "client_nonce_hash": nonce_hash,
            "poll_hash": poll_hash,
            "local_callback_url": local_callback_url,
            "local_state": local_state,
        },
        _DESKTOP_OAUTH_TTL_SEC,
    )
    await _cache_set_json(
        _desktop_poll_key(poll_hash),
        {
            "status": "pending",
            "provider": provider,
            "client_nonce_hash": nonce_hash,
        },
        _DESKTOP_OAUTH_TTL_SEC,
    )

    return {
        "status": "OK",
        "authorize_url": authorize_url,
        "poll_id": poll_id,
        "cloud_callback_url": cloud_callback_url,
    }


@auth_router.get(
    "/desktop/callback/{provider}",
    operation_id="desktop_oauth_callback",
)
async def desktop_oauth_callback(
    provider: str,
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
):
    clean_provider = (provider or "").strip().lower()
    if clean_provider not in _ALLOWED_DESKTOP_PROVIDERS:
        return _render_desktop_html(
            "80degrees — Sign-In Failed",
            "Unsupported OAuth provider",
            "The requested sign-in provider is not supported.",
            is_error=True,
            status_code=400,
        )

    if not state or len(state) < 16:
        return _render_desktop_html(
            "80degrees — Sign-In Failed",
            "Invalid OAuth state",
            "This sign-in link is missing a valid state token. Please start sign-in again from 80degrees.",
            is_error=True,
            status_code=400,
        )

    state_row = await _atomic_cache_pop(_desktop_state_key(_sha256_hex(state)))
    if not state_row or state_row.get("provider") != clean_provider:
        return _render_desktop_html(
            "80degrees — Sign-In Failed",
            "Sign-in link expired",
            "This sign-in session expired or was already completed. Please try again from 80degrees.",
            is_error=True,
            status_code=400,
        )

    poll_hash = str(state_row.get("poll_hash") or "")
    client_nonce_hash = str(state_row.get("client_nonce_hash") or "")
    local_callback_url = state_row.get("local_callback_url")
    local_state = state_row.get("local_state")

    async def _fail(message: str, err_code: str = "oauth_exchange_failed"):
        if poll_hash:
            await _cache_set_json(
                _desktop_poll_key(poll_hash),
                {
                    "status": "error",
                    "error": message,
                    "code": err_code,
                    "provider": clean_provider,
                    "client_nonce_hash": client_nonce_hash,
                },
                _DESKTOP_EXCHANGE_TTL_SEC,
            )
        if isinstance(local_callback_url, str) and local_callback_url:
            params: dict[str, str] = {"error": err_code}
            if isinstance(local_state, str) and local_state:
                params["state"] = local_state
            return RedirectResponse(
                url=_append_query_params(local_callback_url, params),
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )
        return _render_desktop_html(
            "80degrees — Sign-In Failed",
            "Sign-in could not be completed",
            message,
            is_error=True,
            status_code=400,
        )

    if error:
        return await _fail(f"OAuth sign-in was cancelled or denied ({error}).", "oauth_denied")

    if not code:
        return await _fail("Missing OAuth authorization code.", "missing_oauth_code")

    redirect_info: dict[str, Any] = {
        "redirectURIOnProviderDashboard": state_row.get("cloud_callback_url")
        or _desktop_cloud_callback_url(clean_provider),
        "redirectURIQueryParams": {"code": code},
    }
    pkce_verifier = state_row.get("pkce_code_verifier")
    if isinstance(pkce_verifier, str) and pkce_verifier:
        redirect_info["pkceCodeVerifier"] = pkce_verifier

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=request.app),
        base_url="http://127.0.0.1:8000",
    ) as client:
        st_res = await client.post(
            "/auth/signinup",
            headers={
                "Content-Type": "application/json",
                "rid": "thirdparty",
                "st-auth-mode": "header",
            },
            json={
                "thirdPartyId": clean_provider,
                "redirectURIInfo": redirect_info,
            },
        )

    if st_res.status_code != 200:
        return await _fail("Provider authorization code exchange failed.")

    st_json = st_res.json()
    st_user = st_json.get("user") if isinstance(st_json, dict) else None
    st_emails = st_user.get("emails") if isinstance(st_user, dict) else None
    st_uid = st_user.get("id") if isinstance(st_user, dict) else None
    primary_email = st_emails[0] if isinstance(st_emails, list) and st_emails else None

    if st_json.get("status") != "OK" or not st_uid or not primary_email:
        reason = (
            st_json.get("reason")
            if isinstance(st_json, dict) and isinstance(st_json.get("reason"), str)
            else "OAuth sign-in was rejected by the authentication server."
        )
        return await _fail(reason)

    st_access_token = st_res.headers.get("st-access-token")
    st_refresh_token = st_res.headers.get("st-refresh-token")

    internal_user_id: Optional[str] = None
    username: Optional[str] = None
    try:
        internal_user = await db_manager.get_user_with_email(email=primary_email)
        if internal_user is not None:
            internal_user_id = str(internal_user.id)
            username = str(internal_user.username) if internal_user.username else None
    except Exception:
        log.warning("[AUTH] [DESKTOP_OAUTH] Could not resolve internal user for %s", primary_email)

    exchange_ticket = secrets.token_urlsafe(32)
    ticket_hash = _sha256_hex(exchange_ticket)
    completed_payload = {
        "status": "OK",
        "provider": clean_provider,
        "client_nonce_hash": client_nonce_hash,
        "access_token": st_access_token,
        "refresh_token": st_refresh_token,
        "ticket_hash": ticket_hash,
        "poll_hash": poll_hash,
        "user": {
            "id": internal_user_id,
            "uid": str(st_uid),
            "email": str(primary_email),
            "username": username,
        },
    }

    await _cache_set_json(
        _desktop_ticket_key(ticket_hash),
        completed_payload,
        _DESKTOP_EXCHANGE_TTL_SEC,
    )
    if poll_hash:
        await _cache_set_json(
            _desktop_poll_key(poll_hash),
            completed_payload,
            _DESKTOP_EXCHANGE_TTL_SEC,
        )

    if isinstance(local_callback_url, str) and local_callback_url:
        redirect_params: dict[str, str] = {"cloud_ticket": exchange_ticket}
        if isinstance(local_state, str) and local_state:
            redirect_params["state"] = local_state
        return RedirectResponse(
            url=_append_query_params(local_callback_url, redirect_params),
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )

    return _render_desktop_html(
        "80degrees — Signed In",
        "Signed in to 80degrees",
        "Authentication succeeded. You can close this browser tab and return to the 80degrees desktop app.",
    )


@auth_router.post(
    "/desktop/exchange",
    operation_id="desktop_oauth_exchange",
)
async def desktop_oauth_exchange(payload: DesktopOAuthExchangeRequest):
    client_nonce = (payload.client_nonce or "").strip()
    if len(client_nonce) < 16 or len(client_nonce) > 256:
        raise HTTPException(status_code=400, detail="Invalid client_nonce")
    actual_nonce_hash = _sha256_hex(client_nonce)

    if payload.ticket:
        raw_ticket = payload.ticket.strip()
        if len(raw_ticket) < 16:
            raise HTTPException(status_code=401, detail="Invalid exchange ticket")
        record = await _atomic_cache_pop(_desktop_ticket_key(_sha256_hex(raw_ticket)))
        if not record or record.get("status") != "OK":
            raise HTTPException(
                status_code=401,
                detail="Expired or already-used desktop OAuth ticket",
            )
        companion_poll_hash = record.get("poll_hash")
        if isinstance(companion_poll_hash, str) and companion_poll_hash:
            await get_cache_engine().delete(_desktop_poll_key(companion_poll_hash))

        expected_hash = str(record.get("client_nonce_hash") or "")
        if not expected_hash or not hmac.compare_digest(actual_nonce_hash, expected_hash):
            raise HTTPException(status_code=403, detail="Client nonce mismatch")

        return {
            "status": "OK",
            "provider": record.get("provider"),
            "user": record.get("user"),
            "access_token": record.get("access_token"),
            "refresh_token": record.get("refresh_token"),
        }

    if payload.poll_id:
        raw_poll = payload.poll_id.strip()
        if len(raw_poll) < 16:
            raise HTTPException(status_code=400, detail="Invalid poll_id")
        poll_key = _desktop_poll_key(_sha256_hex(raw_poll))
        peeked = await _cache_get_json(poll_key)
        if not peeked:
            return {"status": "expired"}

        expected_hash = str(peeked.get("client_nonce_hash") or "")
        if not expected_hash or not hmac.compare_digest(actual_nonce_hash, expected_hash):
            await get_cache_engine().delete(poll_key)
            raise HTTPException(status_code=403, detail="Client nonce mismatch")

        if peeked.get("status") == "pending":
            return {"status": "pending"}

        record = await _atomic_cache_pop(poll_key)
        if not record:
            return {"status": "expired"}

        companion_ticket_hash = record.get("ticket_hash")
        if isinstance(companion_ticket_hash, str) and companion_ticket_hash:
            await get_cache_engine().delete(_desktop_ticket_key(companion_ticket_hash))

        if record.get("status") == "error":
            raise HTTPException(
                status_code=400,
                detail=str(record.get("error") or "Desktop OAuth sign-in failed"),
            )

        return {
            "status": "OK",
            "provider": record.get("provider"),
            "user": record.get("user"),
            "access_token": record.get("access_token"),
            "refresh_token": record.get("refresh_token"),
        }

    raise HTTPException(status_code=400, detail="Either ticket or poll_id is required")
