"""Integration tests for ADK 2.17.1 chat root, Pro specialists, HITL, OTel & JSON logs."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

from google.adk.memory import InMemoryMemoryService
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import PrivateAttr

from app.agent import (
    build_confirmation_response_content,
    build_milewise_app,
    extract_pending_confirmations,
)
from app.config import Settings
from app.observability.logging import JsonLogFormatter
from app.observability.tracing import configure_tracing
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository


class _FakeScriptedConciergeLlm(BaseLlm):
  """Deterministic fake BaseLlm driving tool calls and summarizer turns."""

  _call_seq: int = PrivateAttr(default=0)
  _contract_id: str = PrivateAttr(default="")

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    self._call_seq += 1
    last_content = llm_request.contents[-1] if llm_request.contents else None
    parts = list(last_content.parts or []) if last_content else []

    if any(getattr(p, "function_response", None) for p in parts):
      fr = next(p.function_response for p in parts if p.function_response)
      payload = dict(fr.response or {})
      if fr.name == "save_lease_contract" and payload.get("contract_id"):
        self._contract_id = str(payload["contract_id"])
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[types.Part(text=f"Tool {fr.name} returned: {json.dumps(payload)}")],
          ),
          partial=False,
      )
      return

    user_text = " ".join(p.text for p in parts if getattr(p, "text", None)).lower()
    if "save my civic lease" in user_text:
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      function_call=types.FunctionCall(
                          id="fc-save-contract-1",
                          name="save_lease_contract",
                          args={
                              "vehicle_name": "2026 Civic Touring",
                              "start_date": "2026-01-01",
                              "end_date": "2028-12-31",
                              "duration_months": 36,
                              "total_miles_allowed": 36000,
                              "excess_mile_rate_usd": 0.25,
                              "start_odometer": 50,
                              "residual_value_usd": 24000.0,
                              "disposition_fee_usd": 395.0,
                              "purchase_option_fee_usd": 300.0,
                          },
                      )
                  )
              ],
          ),
          partial=False,
      )
      return

    if "log 18420" in user_text and self._contract_id:
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      function_call=types.FunctionCall(
                          id="fc-log-anom-1",
                          name="record_odometer_reading",
                          args={
                              "contract_id": self._contract_id,
                              "reading_miles": 18420,
                              "reading_date": "2026-01-05",
                              "note": "Ski weekend check",
                          },
                      )
                  )
              ],
          ),
          partial=False,
      )
      return

    yield LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text="Ready to assist with your lease.")]),
        partial=False,
    )


async def _collect(
    runner: Runner,
    *,
    user_id: str,
    session_id: str,
    message: types.Content,
    invocation_id: str | None = None,
) -> list[Any]:
  events: list[Any] = []
  kwargs: dict[str, Any] = {
      "user_id": user_id,
      "session_id": session_id,
      "new_message": message,
  }
  if invocation_id is not None:
    kwargs["invocation_id"] = invocation_id
  async for ev in runner.run_async(**kwargs):
    events.append(ev)
  return events


async def test_multi_agent_topology_and_routing_config(
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """Verify chat root uses FLASH_MODEL while read-only specialists use PRO_MODEL."""
  settings = Settings(
      _env_file=None,
      flash_model="gemini-3.8-flash",
      pro_model="gemini-3.1-pro-preview",
  )
  app, handles = build_milewise_app(settings, LedgerService(sqlite_repo))

  assert app.name == "milewise"
  assert handles.root_agent.model == "gemini-3.8-flash"
  assert handles.root_agent.include_contents == "default"
  assert handles.root_agent.sub_agents == []
  assert handles.contract_extractor.model == "gemini-3.1-pro-preview"
  assert handles.contract_extractor.mode == "task"
  assert handles.contract_extractor.disallow_transfer_to_parent is True
  assert handles.contract_extractor.disallow_transfer_to_peers is True
  assert handles.financial_strategist.model == "gemini-3.1-pro-preview"
  assert handles.financial_strategist.mode == "task"
  assert handles.financial_strategist.disallow_transfer_to_parent is True
  assert handles.financial_strategist.disallow_transfer_to_peers is True
  root_tool_names = {t.name for t in handles.root_agent.tools}
  assert {"contract_extractor", "financial_strategist", "list_my_contracts", "list_recent_readings"} <= root_tool_names

  # Specialists must remain strictly read-only with zero confirmation-gated write tools
  for specialist in (handles.contract_extractor, handles.financial_strategist):
    tool_names = {t.name for t in specialist.tools}
    assert not (
        tool_names
        & {
            "save_lease_contract",
            "record_odometer_reading",
            "void_or_correct_odometer_reading",
            "add_planned_trip",
        }
    )


async def test_end_to_end_hitl_reject_approve_logs_and_otel_spans(
    tmp_path: Path,
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """Verify HITL reject/approve persistence, JSON intent/outcome logs, and OTel spans."""
  span_exporter = InMemorySpanExporter()
  configure_tracing(exporter=span_exporter)

  obs_logger = logging.getLogger("milewise.observability")
  captured_logs: list[dict[str, Any]] = []

  class _ListHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
      formatted = JsonLogFormatter().format(record)
      captured_logs.append(json.loads(formatted))

  handler = _ListHandler()
  obs_logger.addHandler(handler)
  obs_logger.setLevel(logging.INFO)

  try:
    settings = Settings(
        _env_file=None,
        sqlite_db_path=str(tmp_path / "ledger.db"),
        session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'adk_sessions.db'}",
    )
    ledger_svc = LedgerService(sqlite_repo)
    fake_llm = _FakeScriptedConciergeLlm(model="fake-flash")
    app, handles = build_milewise_app(
        settings,
        ledger_svc,
        flash_model_override=fake_llm,
        pro_model_override=fake_llm,
        summarizer_llm=fake_llm,
        default_user_id="driver_1",
    )
    session_svc = DatabaseSessionService(db_url=settings.session_db_url)
    memory_svc = InMemoryMemoryService()

    # 1. Pause + REJECT save_lease_contract -> 0 rows persisted
    sess1 = await session_svc.create_session(app_name="milewise", user_id="driver_1")
    runner1 = Runner(app=app, session_service=session_svc, memory_service=memory_svc)
    pause1 = await _collect(
        runner1,
        user_id="driver_1",
        session_id=sess1.id,
        message=types.Content(role="user", parts=[types.Part(text="Please save my Civic lease")]),
    )
    pending1 = extract_pending_confirmations(pause1)
    assert len(pending1) == 1
    assert pending1[0]["tool_name"] == "save_lease_contract"
    assert await sqlite_repo.list_contracts("driver_1") == []

    await _collect(
        runner1,
        user_id="driver_1",
        session_id=sess1.id,
        invocation_id=pending1[0]["invocation_id"],
        message=build_confirmation_response_content(pending1[0]["approval_id"], False),
    )
    assert await sqlite_repo.list_contracts("driver_1") == []

    # 2. Pause + APPROVE in fresh Runner -> 1 contract persisted cleanly
    sess2 = await session_svc.create_session(app_name="milewise", user_id="driver_1")
    pause2 = await _collect(
        runner1,
        user_id="driver_1",
        session_id=sess2.id,
        message=types.Content(role="user", parts=[types.Part(text="Save my Civic lease now")]),
    )
    pending2 = extract_pending_confirmations(pause2)
    assert len(pending2) == 1
    runner2 = Runner(app=app, session_service=session_svc, memory_service=memory_svc)
    await _collect(
        runner2,
        user_id="driver_1",
        session_id=sess2.id,
        invocation_id=pending2[0]["invocation_id"],
        message=build_confirmation_response_content(pending2[0]["approval_id"], True),
    )
    contracts = await sqlite_repo.list_contracts("driver_1")
    assert len(contracts) == 1

    # 3. Anomalous odometer reading -> pauses -> approve -> saved as 'anomalous'
    pause3 = await _collect(
        runner2,
        user_id="driver_1",
        session_id=sess2.id,
        message=types.Content(role="user", parts=[types.Part(text="Log 18420 on 2026-01-05")]),
    )
    pending3 = extract_pending_confirmations(pause3)
    assert len(pending3) == 1
    assert pending3[0]["tool_name"] == "record_odometer_reading"
    assert "daily_spike" in pending3[0]["payload"]["anomaly_flags"]
    assert await sqlite_repo.list_readings("driver_1", contracts[0].contract_id) == []

    await _collect(
        runner2,
        user_id="driver_1",
        session_id=sess2.id,
        invocation_id=pending3[0]["invocation_id"],
        message=build_confirmation_response_content(pending3[0]["approval_id"], True),
    )
    readings = await sqlite_repo.list_readings("driver_1", contracts[0].contract_id)
    assert len(readings) == 1
    assert readings[0].status == "anomalous"

    # 4. Assert structured JSON Intent/Outcome ordering, hashed user_id, and OTel spans
    intent_idx = next(i for i, e in enumerate(captured_logs) if e["event_type"] == "tool_intent")
    outcome_idx = next(i for i, e in enumerate(captured_logs) if e["event_type"] == "tool_outcome")
    assert intent_idx < outcome_idx
    assert all(e["user_id_hash"] != "driver_1" for e in captured_logs if e["user_id_hash"])
    assert handles.memory_plugin.enqueue_success_count >= 1

    spans = span_exporter.get_finished_spans()
    assert any(s.name.startswith("milewise.tool.") for s in spans)
  finally:
    obs_logger.removeHandler(handler)


async def test_memory_plugin_failure_never_breaks_user_turn(
    tmp_path: Path,
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """Memory enqueue errors log a warning and keep chat turns operational."""

  class _FailingMemoryService(InMemoryMemoryService):
    async def add_events_to_memory(self, **kwargs: Any) -> None:
      raise TimeoutError("Simulated Memory Bank outage")

  settings = Settings(
      _env_file=None,
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'mem_fail.db'}",
  )
  fake_llm = _FakeScriptedConciergeLlm(model="fake-flash")
  app, handles = build_milewise_app(
      settings,
      LedgerService(sqlite_repo),
      flash_model_override=fake_llm,
      pro_model_override=fake_llm,
      summarizer_llm=fake_llm,
  )
  session_svc = DatabaseSessionService(db_url=settings.session_db_url)
  sess = await session_svc.create_session(app_name="milewise", user_id="u_mem")
  runner = Runner(
      app=app,
      session_service=session_svc,
      memory_service=_FailingMemoryService(),
  )
  events = await _collect(
      runner,
      user_id="u_mem",
      session_id=sess.id,
      message=types.Content(role="user", parts=[types.Part(text="Hello concierge")]),
  )
  assert events
  assert handles.memory_plugin.enqueue_error_count == 1
