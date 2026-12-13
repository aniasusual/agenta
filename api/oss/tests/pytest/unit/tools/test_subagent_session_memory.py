"""Deterministic subagent child session_id derivation in ToolsRouter._call_workflow_tool."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from oss.src.apis.fastapi.tools.router import ToolsRouter
from oss.tests.pytest.utils.sharing import NoopRunAdmission


@pytest.mark.asyncio
async def test_subagent_child_session_id_is_stable_across_turns_and_isolated_by_thread_and_slug(
    monkeypatch,
):
    router = ToolsRouter(run_admission=NoopRunAdmission(), tools_service=MagicMock())
    project_id = uuid4()

    session_by_run_id = {
        "turn_1_in_cos_thread_A": "sess_cos_thread_A",
        "turn_2_in_cos_thread_A": "sess_cos_thread_A",
        "turn_1_in_cos_thread_B": "sess_cos_thread_B",
    }

    class _FakeResult:
        def __init__(self, val):
            self._val = val

        def first(self):
            return (self._val,) if self._val else None

    class _FakeDbSess:
        async def execute(self, _stmt, params):
            return _FakeResult(session_by_run_id.get(params["rid"]))

    class _FakeEngine:
        @asynccontextmanager
        async def session(self):
            yield _FakeDbSess()

    monkeypatch.setattr(
        "oss.src.apis.fastapi.tools.router.get_transactions_engine",
        lambda: _FakeEngine(),
    )

    # 1. Two consecutive turns in the SAME parent Chief of Staff thread get the EXACT SAME child session_id for Sales
    sales_turn_1 = await router._resolve_child_subagent_session_id(
        project_id=project_id,
        parent_run_id="turn_1_in_cos_thread_A",
        target_key="variant.sales-1xwwah",
    )
    sales_turn_2 = await router._resolve_child_subagent_session_id(
        project_id=project_id,
        parent_run_id="turn_2_in_cos_thread_A",
        target_key="variant.sales-1xwwah",
    )
    assert sales_turn_1 is not None
    assert sales_turn_1.startswith("sub_")
    assert sales_turn_1 == sales_turn_2

    # 2. A DIFFERENT subagent (`growth`) in the same parent thread gets its OWN distinct child session_id (parallel fan-out safe)
    growth_turn_1 = await router._resolve_child_subagent_session_id(
        project_id=project_id,
        parent_run_id="turn_1_in_cos_thread_A",
        target_key="variant.growth-b7yk55",
    )
    assert growth_turn_1 is not None
    assert growth_turn_1 != sales_turn_1

    # 3. A DIFFERENT Chief of Staff chat thread (`thread_B`) gets an isolated child session_id for Sales
    sales_other_thread = await router._resolve_child_subagent_session_id(
        project_id=project_id,
        parent_run_id="turn_1_in_cos_thread_B",
        target_key="variant.sales-1xwwah",
    )
    assert sales_other_thread is not None
    assert sales_other_thread != sales_turn_1


@pytest.mark.asyncio
async def test_subagent_child_session_id_uses_parent_session_id_header_when_parent_run_id_absent():
    """When called with Authorization: ApiKey (no RunnerToken run_envelope),
    x-agenta-parent-session-id header provides deterministic child session continuity
    without touching Postgres."""
    router = ToolsRouter(run_admission=NoopRunAdmission(), tools_service=MagicMock())
    project_id = uuid4()
    fake_req = SimpleNamespace(
        headers={"x-agenta-parent-session-id": "sess_cos_apikey_thread_1"}
    )

    child_turn_1 = await router._resolve_child_subagent_session_id(
        project_id=project_id,
        parent_run_id=None,
        target_key="variant.product-0002",
        request=fake_req,
    )
    child_turn_2 = await router._resolve_child_subagent_session_id(
        project_id=project_id,
        parent_run_id=None,
        target_key="variant.product-0002",
        request=fake_req,
    )
    child_growth = await router._resolve_child_subagent_session_id(
        project_id=project_id,
        parent_run_id=None,
        target_key="variant.growth-0005",
        request=fake_req,
    )

    assert child_turn_1 is not None
    assert child_turn_1.startswith("sub_")
    assert child_turn_1 == child_turn_2
    assert child_growth is not None
    assert child_growth != child_turn_1


@pytest.mark.asyncio
async def test_streaming_bypass_gzip_flushes_small_ndjson_heartbeats_over_tcp_immediately():
    """Regression proof for the 300s GZipMiddleware zlib-buffering timeout bug:
    even when a client sends Accept-Encoding: gzip, application/x-ndjson responses
    must bypass GZipMiddleware so <100-byte heartbeats flush over real TCP Uvicorn
    immediately instead of buffering until stream EOF."""
    import asyncio
    import socket
    import time

    import httpx
    import uvicorn
    from fastapi import FastAPI
    from fastapi.middleware.gzip import GZipMiddleware
    from fastapi.responses import StreamingResponse
    from starlette.middleware.base import BaseHTTPMiddleware

    class _StreamingBypassGZip:
        def __init__(self, app, *, minimum_size: int = 1000, compresslevel: int = 5):
            self._raw_app = app
            self._gzip_app = GZipMiddleware(
                app, minimum_size=minimum_size, compresslevel=compresslevel
            )

        async def __call__(self, scope, receive, send):
            if scope.get("type") == "http":
                for k, v in scope.get("headers") or ():
                    if k == b"accept":
                        accept_lc = v.lower()
                        if (
                            b"application/x-ndjson" in accept_lc
                            or b"text/event-stream" in accept_lc
                        ):
                            await self._raw_app(scope, receive, send)
                            return
                        break
            await self._gzip_app(scope, receive, send)

    app = FastAPI()

    class _PassThroughMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            return await call_next(request)

    app.add_middleware(_PassThroughMiddleware)
    app.add_middleware(_StreamingBypassGZip, minimum_size=1000, compresslevel=5)

    @app.post("/tools/call")
    async def _stream_ndjson():
        async def _gen():
            for i in range(3):
                yield f'{{"kind":"heartbeat","seq":{i}}}\n'
                await asyncio.sleep(0.08)
            yield '{"kind":"result","call":{"ok":true}}\n'

        return StreamingResponse(
            _gen(),
            media_type="application/x-ndjson",
            headers={"Content-Encoding": "identity", "Cache-Control": "no-cache"},
        )

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    srv_task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)

    arrivals: list[tuple[float, str]] = []
    try:
        t0 = time.monotonic()
        async with httpx.AsyncClient() as client:
            async with client.stream(
                "POST",
                f"http://127.0.0.1:{port}/tools/call",
                headers={
                    "Accept": "application/x-ndjson",
                    "Accept-Encoding": "gzip, deflate",
                },
            ) as resp:
                assert resp.headers.get("content-encoding") == "identity"
                async for line in resp.aiter_lines():
                    if line.strip():
                        arrivals.append((time.monotonic() - t0, line.strip()))
    finally:
        server.should_exit = True
        await srv_task
        sock.close()

    assert len(arrivals) == 4
    # First heartbeat arrives right away (< 100ms), BEFORE the 3 * 80ms = 240ms total stream duration!
    assert arrivals[0][0] < 0.14
    assert arrivals[-1][0] - arrivals[0][0] >= 0.15


@pytest.mark.asyncio
async def test_workflow_tool_ndjson_single_flight_survives_apikey_midstream_reconnect(
    monkeypatch,
):
    """When an ApiKey caller drops mid-stream (e.g. proxy TCP reset) and reconnects
    within the 350ms grace window carrying the same x-agenta-parent-session-id + tool_call.id,
    single-flight re-attaches to the running subagent workflow instead of cancelling or double-spawning it."""
    import asyncio
    import json

    from oss.src.core.tools.dtos import ToolCall, ToolCallData, ToolCallFunction
    from oss.tests.pytest.utils.principals import make_envelope

    async def _allow(**_kwargs):
        return True

    monkeypatch.setattr("oss.src.apis.fastapi.tools.router.check_action_access", _allow)

    invoke_calls = 0

    class _SlowWorkflowsService:
        async def invoke_workflow(
            self,
            *,
            project_id,
            user_id,
            request,
            envelope,
            timeout=None,
            admitted_agent_id=None,
        ):
            nonlocal invoke_calls
            invoke_calls += 1
            await asyncio.sleep(0.22)
            return SimpleNamespace(
                data=SimpleNamespace(outputs="Subagent completed once"),
                status=SimpleNamespace(code=200, message=None),
            )

    router = ToolsRouter(
        run_admission=NoopRunAdmission(),
        tools_service=SimpleNamespace(),
        workflows_service=_SlowWorkflowsService(),
    )
    pid = str(uuid4())
    uid = str(uuid4())

    def _make_apikey_req():
        return SimpleNamespace(
            state=SimpleNamespace(
                project_id=pid,
                user_id=uid,
                run_envelope=make_envelope(run_id=None),
            ),
            headers={
                "accept": "application/x-ndjson",
                "x-agenta-parent-session-id": "sess_cos_parent_reconnect",
            },
        )

    body = ToolCall(
        data=ToolCallData(
            id="call_subagent_reconnect_1",
            function=ToolCallFunction(
                name="workflow.variant.product-0002",
                arguments='{"prompt":"Write PRD"}',
            ),
        )
    )

    # First stream connects, reads initial heartbeat, then disconnects mid-flight
    resp1 = await router.call_tool(request=_make_apikey_req(), body=body)
    aiter1 = resp1.body_iterator.__aiter__()
    first_chunk = await aiter1.__anext__()
    first_frame = json.loads(first_chunk.decode() if isinstance(first_chunk, bytes) else first_chunk)
    assert first_frame["kind"] == "heartbeat"
    await resp1.body_iterator.aclose()

    # Reconnect within 50ms (< 350ms grace window) — must attach to same in-flight task!
    await asyncio.sleep(0.05)
    resp2 = await router.call_tool(request=_make_apikey_req(), body=body)
    frames = []
    async for chunk in resp2.body_iterator:
        raw = chunk.decode() if isinstance(chunk, bytes) else chunk
        for line in raw.splitlines():
            if line.strip():
                frames.append(json.loads(line))

    assert invoke_calls == 1
    result_frames = [f for f in frames if f.get("kind") == "result"]
    assert len(result_frames) == 1
    assert json.loads(result_frames[0]["call"]["data"]["content"]) == "Subagent completed once"
