"""Unit tests for ``WorkflowsService.invoke_workflow_live`` streaming fold + 406 batch fallback."""

from __future__ import annotations

import inspect
import json
from contextlib import contextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from agenta.sdk.decorators.running import WorkflowServiceRequest
from oss.src.core.workflows.service import WorkflowsService
from oss.tests.pytest.utils.principals import make_envelope

_SERVICES_URL = "http://services.internal:8080"


def _service() -> WorkflowsService:
    return WorkflowsService(workflows_dao=AsyncMock())


@contextmanager
def _mock_httpx_stream_and_post(transport: httpx.MockTransport):
    real_client = httpx.AsyncClient

    def _factory(**kwargs):
        return real_client(transport=transport, **kwargs)

    import oss.src.core.workflows.service as svc_mod

    orig = svc_mod.httpx.AsyncClient
    orig_url = svc_mod.env.agenta.services_url
    svc_mod.httpx.AsyncClient = _factory
    svc_mod.env.agenta.services_url = _SERVICES_URL
    try:
        yield
    finally:
        svc_mod.httpx.AsyncClient = orig
        svc_mod.env.agenta.services_url = orig_url


def test_invoke_workflow_live_requires_keyword_envelope():
    param = inspect.signature(WorkflowsService.invoke_workflow_live).parameters[
        "envelope"
    ]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty


async def test_invoke_workflow_live_streams_ndjson_and_folds_agent_events():
    svc = _service()
    svc._prepare_invoke = AsyncMock(
        return_value=("Secret tok", f"{_SERVICES_URL}/agent/v0")
    )
    seen_accepts: list[str] = []

    ndjson_lines = [
        json.dumps({"type": "message_start", "data": {"id": "m1"}}),
        json.dumps(
            {"type": "message_delta", "data": {"id": "m1", "delta": "Launch film "}}
        ),
        json.dumps(
            {"type": "message_delta", "data": {"id": "m1", "delta": "complete."}}
        ),
        json.dumps({"type": "message_end", "data": {"id": "m1"}}),
        json.dumps({"type": "done", "data": {"stopReason": "end_turn"}}),
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        seen_accepts.append(request.headers.get("accept", ""))
        return httpx.Response(
            200,
            headers={
                "content-type": "application/x-ndjson",
                "x-ag-trace-id": "trace-live-1",
            },
            content=("\n".join(ndjson_lines) + "\n").encode("utf-8"),
        )

    with _mock_httpx_stream_and_post(httpx.MockTransport(handle)):
        res = await svc.invoke_workflow_live(
            project_id=uuid4(),
            user_id=uuid4(),
            request=WorkflowServiceRequest(),
            envelope=make_envelope(),
            timeout_s=1200.0,
        )

    assert seen_accepts == ["application/x-ndjson"]
    assert res.status.code == 200
    assert res.trace_id == "trace-live-1"
    assert res.data.outputs == {
        "messages": [{"role": "assistant", "content": "Launch film complete."}],
        "stop_reason": "end_turn",
    }


async def test_invoke_workflow_live_falls_back_to_json_on_406_batch_only_workflow():
    svc = _service()
    svc._prepare_invoke = AsyncMock(
        return_value=("Secret tok", f"{_SERVICES_URL}/custom")
    )
    seen_accepts: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        accept = request.headers.get("accept", "")
        seen_accepts.append(accept)
        if "application/x-ndjson" in accept:
            return httpx.Response(
                406,
                headers={"content-type": "application/json"},
                json={"detail": "Batch workflow only"},
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"status": {"code": 200}, "data": {"outputs": {"score": 0.98}}},
        )

    with _mock_httpx_stream_and_post(httpx.MockTransport(handle)):
        res = await svc.invoke_workflow_live(
            project_id=uuid4(),
            user_id=uuid4(),
            request=WorkflowServiceRequest(),
            envelope=make_envelope(),
            timeout_s=1200.0,
        )

    assert seen_accepts == ["application/x-ndjson", "application/json"]
    assert res.status.code == 200
    assert res.data.outputs == {"score": 0.98}


async def test_invoke_workflow_live_converts_streamed_error_event_to_error_batch_response():
    svc = _service()
    svc._prepare_invoke = AsyncMock(
        return_value=("Secret tok", f"{_SERVICES_URL}/agent/v0")
    )

    ndjson_lines = [
        json.dumps(
            {
                "type": "error",
                "data": {"message": "Model quota exceeded", "code": "quota"},
            }
        ),
    ]

    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/x-ndjson"},
            content=("\n".join(ndjson_lines) + "\n").encode("utf-8"),
        )

    with _mock_httpx_stream_and_post(httpx.MockTransport(handle)):
        res = await svc.invoke_workflow_live(
            project_id=uuid4(),
            user_id=uuid4(),
            request=WorkflowServiceRequest(),
            envelope=make_envelope(),
            timeout_s=1200.0,
        )

    assert res.status.code == 500
    assert "Model quota exceeded" in (res.status.message or "")
