"""Quantitative performance benchmark for full ADK Runner + 3-plugin turn overhead."""

from __future__ import annotations

import os
import time
from collections.abc import AsyncGenerator
from datetime import date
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

from app.agent import build_milewise_app
from app.config import Settings
from app.models.schemas import LeaseContractInput, OdometerEntryInput
from app.observability.tracing import configure_tracing
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository


class _PerfToolLlm(BaseLlm):
  """Minimal fake LLM calling calculate_mileage_projection per turn."""

  _contract_id: str = PrivateAttr(default="")

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    last = llm_request.contents[-1] if llm_request.contents else None
    parts = list(last.parts or []) if last else []
    if any(getattr(p, "function_response", None) for p in parts):
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[types.Part(text="Grounded projection cost $0.00.")],
          ),
          partial=False,
      )
      return

    yield LlmResponse(
        content=types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(
                        id="fc-perf",
                        name="calculate_mileage_projection",
                        args={"contract_id": self._contract_id, "as_of_date": "2026-06-01"},
                    )
                )
            ],
        ),
        partial=False,
    )


async def test_perf_adk_harness_turn_overhead_p95_under_150ms(
    tmp_path: Path,
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """Full Runner + 3 plugins + SQLite session + OTel overhead stays under 150 ms p95."""
  configure_tracing(exporter=InMemorySpanExporter())
  svc = LedgerService(sqlite_repo)
  saved = await svc.save_contract(
      "u_perf",
      LeaseContractInput(
          vehicle_name="2026 Perf Lease",
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
      ),
  )
  await svc.record_reading(
      "u_perf",
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=4_500,
          reading_date=date(2026, 6, 1),
      ),
  )

  settings = Settings(
      _env_file=None,
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'perf_sessions.db'}",
  )
  fake_llm = _PerfToolLlm(model="fake-flash")
  fake_llm._contract_id = saved.contract_id
  app, _ = build_milewise_app(
      settings,
      svc,
      flash_model_override=fake_llm,
      pro_model_override=fake_llm,
      summarizer_llm=fake_llm,
  )
  session_svc = DatabaseSessionService(db_url=settings.session_db_url)
  memory_svc = InMemoryMemoryService()
  runner = Runner(app=app, session_service=session_svc, memory_service=memory_svc)

  turn_ms: list[float] = []
  for idx in range(20):
    sess = await session_svc.create_session(app_name="milewise", user_id="u_perf")
    t0 = time.perf_counter()
    events: list[Any] = []
    async for ev in runner.run_async(
        user_id="u_perf",
        session_id=sess.id,
        new_message=types.Content(role="user", parts=[types.Part(text=f"Check projection {idx}")]),
    ):
      events.append(ev)
    turn_ms.append((time.perf_counter() - t0) * 1000.0)
    assert events

  _ci_factor = 3.0 if os.getenv("GITHUB_ACTIONS") == "true" else 1.0
  ordered = sorted(turn_ms[2:])  # Exclude first-two SQLAlchemy warmup turns
  p95 = ordered[int(0.95 * (len(ordered) - 1))]
  assert p95 < 150.0 * _ci_factor, f"ADK 3-plugin harness p95 overhead too high: {p95:.2f} ms"


async def test_perf_plugin_callbacks_p95_under_10ms() -> None:
  """Isolated policy & observability plugin hooks stay under 10 ms p95."""
  from types import SimpleNamespace

  from app.plugins.observability_plugin import MileWiseObservabilityPlugin
  from app.plugins.policy_plugin import MileWisePolicyPlugin

  policy = MileWisePolicyPlugin()
  obs = MileWiseObservabilityPlugin()

  fake_ctx = SimpleNamespace(
      agent_name="milewise_concierge",
      invocation_id="inv_perf",
      user_id="u_perf",
      session=SimpleNamespace(id="sess_perf", user_id="u_perf"),
  )
  fake_user_msg = types.Content(
      role="user",
      parts=[types.Part(text="VIN 1HGCM82633A004352 check projection")],
  )
  fake_req = LlmRequest(
      model="fake-flash",
      contents=[types.Content(role="user", parts=[types.Part(text="What is my lease projection?")])],
  )
  fake_resp = LlmResponse(
      content=types.Content(
          role="model",
          parts=[types.Part(text="Status summary looks healthy without ungrounded currency.")],
      ),
      partial=False,
  )

  latencies_ms: list[float] = []
  for _ in range(50):
    t0 = time.perf_counter()
    await obs.on_user_message_callback(invocation_context=fake_ctx, user_message=fake_user_msg)  # type: ignore[arg-type]
    await obs.before_model_callback(callback_context=fake_ctx, llm_request=fake_req)  # type: ignore[arg-type]
    assert await policy.before_model_callback(callback_context=fake_ctx, llm_request=fake_req) is None  # type: ignore[arg-type]
    await policy.after_model_callback(callback_context=fake_ctx, llm_response=fake_resp)  # type: ignore[arg-type]
    latencies_ms.append((time.perf_counter() - t0) * 1000.0)

  _ci_factor = 3.0 if os.getenv("GITHUB_ACTIONS") == "true" else 1.0
  ordered = sorted(latencies_ms[2:])
  p95 = ordered[int(0.95 * (len(ordered) - 1))]
  assert p95 < 10.0 * _ci_factor, f"Isolated plugin hook p95 overhead too high: {p95:.2f} ms"
