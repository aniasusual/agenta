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
