"""Regression tests for rc3 trusted-figure grounding, auto-recalc, and contract-aware fallback."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from google.adk.memory import InMemoryMemoryService
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types

from app.agent import build_milewise_app
from app.config import Settings
from app.models.schemas import LeaseContractInput, OdometerEntryInput
from app.plugins.policy_plugin import (
  FALLBACK_UNGROUNDED_MATH_ACTIVE_CONTRACT_MESSAGE,
  FALLBACK_UNGROUNDED_MATH_MESSAGE,
  MileWisePolicyPlugin,
)
from app.security.prompt_patterns import extract_claim_numbers, extract_trusted_numbers
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository


def _user(text: str) -> types.Content:
  return types.Content(role="user", parts=[types.Part.from_text(text=text)])


def _claim(text: str) -> LlmResponse:
  return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]), partial=False)


def test_numeric_extraction_handles_rounding_and_skips_identifiers() -> None:
  """Trusted extraction captures floats/strings accurately while ignoring dates and IDs."""
  trusted = extract_trusted_numbers(
      {
          "contract_id": "c_987654",
          "reading_date": "2027-01-19",
          "trip_miles": 300,
          "updated_projected_end_miles": 42000.4,
          "note": "Daily 62 miles commute",
      }
  )
  assert {"300", "42000.4", "42000", "62"}.issubset(trusted)
  assert "987654" not in trusted
  assert "2027" not in trusted
  assert extract_claim_numbers("Projected end is 42,000 miles at $1,500.00 cost.") == {"42000", "1500"}


async def test_memory_habit_and_trip_tool_output_ground_claims_per_turn() -> None:
  """Memory habits and non-calculator tool outputs ground matching numbers, not new figures."""
  plugin = MileWisePolicyPlugin()
  state: dict[str, Any] = {}

  req = LlmRequest(contents=[_user("What do you remember about my driving habits?")])
  req._insert_transient_user_content(
      [_user("<PAST_CONVERSATIONS>\n- I commute 62 miles round trip.\n</PAST_CONVERSATIONS>")]
  )
  ctx_mem = SimpleNamespace(agent_name="milewise_concierge", invocation_id="inv_mem", state=state)
  assert await plugin.before_model_callback(callback_context=ctx_mem, llm_request=req) is None

  # Quoting the driver's recalled "62 miles" in a financial context is grounded.
  assert (
      await plugin.after_model_callback(
          callback_context=ctx_mem,
          llm_response=_claim("Your projected commute is 62 miles per day."),
      )
  ) is None

  # Adding an invented "$1,750" in the same turn is not grounded.
  blocked = await plugin.after_model_callback(
      callback_context=ctx_mem,
      llm_response=_claim("Your projected commute is 62 miles and overage cost is $1,750."),
  )
  assert blocked is not None
  assert blocked.content.parts[0].text == FALLBACK_UNGROUNDED_MATH_MESSAGE

  # Trip write tool output grounds updated_projected_end_miles even after after_run_callback (HITL pause).
  ctx_trip = SimpleNamespace(agent_name="milewise_concierge", invocation_id="inv_trip", state=state)
  await plugin.after_tool_callback(
      tool=SimpleNamespace(name="add_planned_trip"),  # type: ignore[arg-type]
      tool_args={},
      tool_context=ctx_trip,  # type: ignore[arg-type]
      result={"trip_id": "t1", "trip_miles": 300, "updated_projected_end_miles": 65500.0},
  )
  await plugin.after_run_callback(invocation_context=SimpleNamespace(invocation_id="inv_trip"))  # type: ignore[arg-type]
  assert (
      await plugin.after_model_callback(
          callback_context=ctx_trip,
          llm_response=_claim("Added your 300 miles trip; projected end is 65,500 miles."),
      )
      is None
  )

  # A new invocation does NOT inherit prior turn's trusted numbers.
  ctx_next = SimpleNamespace(agent_name="milewise_concierge", invocation_id="inv_next", state=state)
  assert (
      await plugin.after_model_callback(
          callback_context=ctx_next,
          llm_response=_claim("Your projected end is still 65,500 miles."),
      )
      is not None
  )


class _AutoRecalcSpyLlm(BaseLlm):
  """Simulates a follow-up answer that omits tool calls until nudged via auto-recalc."""

  always_ungrounded: bool = False
  calls: int = 0
  saw_skip_signature: bool = False

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    del stream
    self.calls += 1
    for content in llm_request.contents or []:
      for part in content.parts or []:
        fc = getattr(part, "function_call", None)
        if fc and fc.name == "calculate_mileage_projection" and part.thought_signature == b"skip_thought_signature_validator":
          self.saw_skip_signature = True

    last = llm_request.contents[-1] if llm_request.contents else None
    has_tool_resp = bool(
        last and any(getattr(p, "function_response", None) is not None for p in (last.parts or []))
    )
    if has_tool_resp and not self.always_ungrounded:
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[types.Part(text="Verified from your ledger: projected overage cost is $1,500.00.")],
          ),
          partial=False,
      )
      return

    yield LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text="Your projected overage cost is $1,500.00.")],
        ),
        partial=False,
    )


async def test_auto_recalc_triggers_once_and_uses_contract_aware_fallback_on_miss(
    tmp_path: Path,
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """Active-contract follow-ups trigger calculate_mileage_projection once before fallback."""
  svc = LedgerService(sqlite_repo, today_provider=lambda: date(2027, 1, 3))
  saved = await svc.save_contract(
      "u_recalc",
      LeaseContractInput(
          vehicle_name="2026 Policy Car",
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
          start_odometer=50,
      ),
  )
  await svc.record_reading(
      "u_recalc",
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=14_050,
          reading_date=date(2027, 1, 1),
      ),
  )

  settings = Settings(
      _env_file=None,
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'recalc.db'}",
  )
  spy = _AutoRecalcSpyLlm(model="fake-flash")
  adk_app, handles = build_milewise_app(
      settings,
      svc,
      flash_model_override=spy,
      pro_model_override=spy,
      summarizer_llm=spy,
  )
  sess_svc = DatabaseSessionService(db_url=settings.session_db_url)
  runner = Runner(app=adk_app, session_service=sess_svc, memory_service=InMemoryMemoryService())
  sess = await sess_svc.create_session(
      app_name="milewise",
      user_id="u_recalc",
      state={"active_contract_id": saved.contract_id},
  )

  # 1. Ungrounded draft auto-triggers calculate_mileage_projection with validator skip signature.
  final_parts: list[str] = []
  async for ev in runner.run_async(
      user_id="u_recalc",
      session_id=sess.id,
      new_message=_user("Summarize what you just told me."),
  ):
    if ev.is_final_response() and ev.content and ev.content.parts:
      final_parts.extend(p.text for p in ev.content.parts if p.text)
  reply = "\n".join(final_parts)
  assert "$1,500.00" in reply
  assert spy.calls == 2
  assert spy.saw_skip_signature is True
  assert handles.policy_plugin.auto_recalc_count == 1
  assert handles.policy_plugin.ungrounded_math_blocked_count == 0

  # 2. If another ungrounded response still fails grounding, active contract shows tailored fallback.
  # Simulate direct second ungrounded check within same invocation id after auto-recalc ran.
  inv_stub = "inv_fail_after_recalc"
  handles.policy_plugin._auto_recalc_invocations.add(inv_stub)
  blocked = await handles.policy_plugin.after_model_callback(
      callback_context=SimpleNamespace(  # type: ignore[arg-type]
          invocation_id=inv_stub,
          agent_name="milewise_concierge",
          state={"active_contract_id": saved.contract_id},
      ),
      llm_response=_claim("Projected cost is $9,999.00."),
  )
  assert blocked is not None
  assert blocked.content.parts[0].text == FALLBACK_UNGROUNDED_MATH_ACTIVE_CONTRACT_MESSAGE
