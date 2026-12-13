import hashlib
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import orjson
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import oss.src.apis.fastapi.auth.router as auth_router_mod


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, bytes] = {}

    async def set(self, key: str, value: bytes, ex: int | None = None):
        self.store[key] = value if isinstance(value, bytes) else value.encode("utf-8")

    async def get(self, key: str):
        return self.store.get(key)

    async def getdel(self, key: str):
        return self.store.pop(key, None)

    async def delete(self, key: str):
        self.store.pop(key, None)


def _build_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(auth_router_mod.auth_router, prefix="/auth")

    @app.get("/auth/authorisationurl")
    async def mock_st_authorisation_url(thirdPartyId: str, redirectURIOnProviderDashboard: str):
        return {
            "status": "OK",
            "urlWithQueryParams": (
                f"https://accounts.google.com/o/oauth2/v2/auth"
                f"?client_id=cloud-client&redirect_uri={redirectURIOnProviderDashboard}&state=st_orig"
            ),
            "pkceCodeVerifier": "pkce_verifier_secret_123",
        }

    @app.post("/auth/signinup")
    async def mock_st_signinup(payload: dict):
        code = payload.get("redirectURIInfo", {}).get("redirectURIQueryParams", {}).get("code")
        if code != "valid_provider_code":
            return {"status": "SIGN_IN_UP_NOT_ALLOWED", "reason": "Invalid OAuth code"}
        from fastapi.responses import JSONResponse

        return JSONResponse(
            {
                "status": "OK",
                "user": {
                    "id": "st-user-uuid-900",
                    "emails": ["founder@80degreeslabs.com"],
                },
            },
            headers={
                "st-access-token": "st_access_jwt_900",
                "st-refresh-token": "st_refresh_tok_900",
            },
        )

    return app


@pytest.mark.asyncio
async def test_desktop_oauth_relay_rejects_open_redirect_callback_urls(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr(auth_router_mod, "get_cache_engine", lambda: fake_redis)
    app = _build_test_app()
    nonce_hash = hashlib.sha256(b"secret_relay_nonce_1234567890").hexdigest()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        evil = await client.post(
            "/auth/desktop/start",
            json={
                "provider": "google",
                "client_nonce_hash": nonce_hash,
                "local_callback_url": "https://evil.attacker.com/api/auth/oauth/google/callback",
            },
        )
        assert evil.status_code == 400
        assert "Untrusted local_callback_url" in evil.text


@pytest.mark.asyncio
async def test_desktop_oauth_relay_ticket_and_single_use_invalidation(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr(auth_router_mod, "get_cache_engine", lambda: fake_redis)

    async def _fake_get_user_with_email(email: str):
        return SimpleNamespace(
            id="01a20000-0000-7000-8000-000000000900",
            uid="st-user-uuid-900",
            email=email,
            username="Animesh Founder",
        )

    monkeypatch.setattr(
        auth_router_mod.db_manager, "get_user_with_email", _fake_get_user_with_email
    )

    app = _build_test_app()
    raw_nonce = "backend_relay_nonce_secret_abcdef123456"
    nonce_hash = hashlib.sha256(raw_nonce.encode("utf-8")).hexdigest()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        start_res = await client.post(
            "/auth/desktop/start",
            json={
                "provider": "google",
                "client_nonce_hash": nonce_hash,
                "local_callback_url": "http://127.0.0.1:53124/api/auth/oauth/google/callback",
                "local_state": "local_state_token_1234567890",
            },
        )
        assert start_res.status_code == 200
        start_data = start_res.json()
        poll_id = start_data["poll_id"]
        relay_state = parse_qs(urlsplit(start_data["authorize_url"]).query)["state"][0]

        # Pending poll before user finishes consent
        pending_res = await client.post(
            "/auth/desktop/exchange",
            json={"poll_id": poll_id, "client_nonce": raw_nonce},
        )
        assert pending_res.status_code == 200
        assert pending_res.json()["status"] == "pending"

        # Provider redirects to fixed cloud callback -> 302 to dynamic local port with cloud_ticket
        cb_res = await client.get(
            "/auth/desktop/callback/google",
            params={"code": "valid_provider_code", "state": relay_state},
            follow_redirects=False,
        )
        assert cb_res.status_code == 302
        loc = cb_res.headers["location"]
        loc_parsed = urlsplit(loc)
        assert loc_parsed.netloc == "127.0.0.1:53124"
        loc_qs = parse_qs(loc_parsed.query)
        assert loc_qs["state"] == ["local_state_token_1234567890"]
        cloud_ticket = loc_qs["cloud_ticket"][0]

        # Redeem ticket once -> returns user + SuperTokens access & refresh tokens
        ex_res = await client.post(
            "/auth/desktop/exchange",
            json={"ticket": cloud_ticket, "client_nonce": raw_nonce},
        )
        assert ex_res.status_code == 200
        ex_data = ex_res.json()
        assert ex_data["status"] == "OK"
        assert ex_data["access_token"] == "st_access_jwt_900"
        assert ex_data["refresh_token"] == "st_refresh_tok_900"
        assert ex_data["user"]["email"] == "founder@80degreeslabs.com"
        assert ex_data["user"]["username"] == "Animesh Founder"

        # Replay of ticket MUST fail 401 AND companion poll_id MUST also be invalidated
        replay_res = await client.post(
            "/auth/desktop/exchange",
            json={"ticket": cloud_ticket, "client_nonce": raw_nonce},
        )
        assert replay_res.status_code == 401

        companion_poll = await client.post(
            "/auth/desktop/exchange",
            json={"poll_id": poll_id, "client_nonce": raw_nonce},
        )
        assert companion_poll.json()["status"] == "expired"
