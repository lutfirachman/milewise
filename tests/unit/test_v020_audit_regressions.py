"""Unit regression tests covering v0.2.0 audit fixes, domain validators, and photo schema."""

from __future__ import annotations

import io
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from PIL import Image

from app.agent import (
    OdometerPhotoExtraction,
    extract_pending_confirmations,
    normalize_odometer_photo_extraction,
)
from app.models.schemas import (
    ConflictError,
    InvalidImageError,
    LeaseContractInput,
    NotFoundError,
    OdometerEntryInput,
    PayloadTooLargeError,
    PlannedTripInput,
    ValidationDomainError,
    VoidCorrectionInput,
)
from app.prompts import build_concierge_instruction, make_concierge_instruction_provider
from app.security.image_validator import validate_image_bytes
from app.security.pii_redactor import PiiRedactor
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository
from app.tools.lease_tools import build_lease_tools


async def test_short_span_trailing_pace_and_same_day_dedupe(
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """P0-2: two close readings (<14d span) must not hijack trailing pace."""
  today = date(2026, 12, 30)
  svc = LedgerService(sqlite_repo, today_provider=lambda: today)
  start = today - timedelta(days=100)
  saved = await svc.save_contract(
      "u_pace",
      LeaseContractInput(
          vehicle_name="2027 Example Crossover",
          start_date=start,
          end_date=start + timedelta(days=1095),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
          start_odometer=10,
      ),
  )
  # Heavy driver (~60 mi/day) then +5 mi on the very next day
  for offset, miles in ((30, 1_810), (60, 3_610), (94, 5_650), (95, 5_655)):
    await svc.record_reading(
        "u_pace",
        OdometerEntryInput(
            contract_id=saved.contract_id,
            reading_miles=miles,
            reading_date=start + timedelta(days=offset),
        ),
    )

  proj = await svc.calculate_projection("u_pace", saved.contract_id, as_of_date=today)
  assert proj.trailing_daily_pace > 50.0
  assert proj.projected_end_miles > 36_000.0
  assert proj.status == "over_cap"

  # P2-2: exact same-day same-miles re-submission is idempotent
  dup = await svc.record_reading(
      "u_pace",
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=5_655,
          reading_date=start + timedelta(days=95),
      ),
  )
  assert dup.already_existed is True


async def test_future_start_clamping_and_validation_bounds(
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """P1-4/5/6 & P2-1/3: validate future dates, trip bounds, duration match, high start odo."""
  today = date(2026, 12, 30)
  svc = LedgerService(sqlite_repo, today_provider=lambda: today)

  # P1-6: 24-month dates vs 60 duration_months rejected
  with pytest.raises(ValueError, match="duration_months"):
    LeaseContractInput(
        vehicle_name="2027 Bad Duration",
        start_date=today,
        end_date=today + timedelta(days=730),
        duration_months=60,
        total_miles_allowed=24_000,
        excess_mile_rate_usd=0.25,
    )

  # P2-3: 250k start odometer accepted cleanly
  future_start = today + timedelta(days=10)
  fut_contract = await svc.save_contract(
      "u_val",
      LeaseContractInput(
          vehicle_name="2022 Used SUV",
          start_date=future_start,
          end_date=future_start + timedelta(days=1095),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
          start_odometer=250_000,
      ),
  )

  # P2-1: future-start projection clamps elapsed to 0 and remaining_days <= total_days
  fut_proj = await svc.calculate_projection("u_val", fut_contract.contract_id, as_of_date=today)
  assert fut_proj.elapsed_days == 0
  assert fut_proj.remaining_days == fut_proj.total_days
  assert fut_proj.prorated_allowance_miles == 0.0

  # Active contract for reading & trip checks
  active_start = today - timedelta(days=120)
  active_end = active_start + timedelta(days=730)
  active = await svc.save_contract(
      "u_val",
      LeaseContractInput(
          vehicle_name="2027 Active Sedan",
          start_date=active_start,
          end_date=active_end,
          duration_months=24,
          total_miles_allowed=20_000,
          excess_mile_rate_usd=0.20,
          start_odometer=50,
      ),
  )
  await svc.record_reading(
      "u_val",
      OdometerEntryInput(
          contract_id=active.contract_id,
          reading_miles=3_100,
          reading_date=active_start + timedelta(days=60),
      ),
  )

  # P1-4: reject future odometer reading > today + 1
  with pytest.raises(ValidationDomainError, match="future"):
    await svc.record_reading(
        "u_val",
        OdometerEntryInput(
            contract_id=active.contract_id,
            reading_miles=3_500,
            reading_date=today + timedelta(days=5),
        ),
    )

  # TZ +1d tolerance allowed
  ok_tz = await svc.record_reading(
      "u_val",
      OdometerEntryInput(
          contract_id=active.contract_id,
          reading_miles=3_200,
          reading_date=today + timedelta(days=1),
      ),
  )
  assert ok_tz.reading_id.startswith("r_")

  # Backdated entry higher than later reading triggers backwards_reading
  flags = await svc.preview_reading_anomalies(
      "u_val",
      OdometerEntryInput(
          contract_id=active.contract_id,
          reading_miles=5_000,
          reading_date=active_start + timedelta(days=45),
      ),
  )
  assert "backwards_reading" in flags

  # P1-5: reject planned trips in past or after lease end
  with pytest.raises(ValidationDomainError, match="past"):
    await svc.add_planned_trip(
        "u_val",
        PlannedTripInput(
            contract_id=active.contract_id,
            title="Old Trip",
            trip_miles=200,
            planned_date=today - timedelta(days=2),
        ),
    )
  with pytest.raises(ValidationDomainError, match="end_date"):
    await svc.add_planned_trip(
        "u_val",
        PlannedTripInput(
            contract_id=active.contract_id,
            title="Late Trip",
            trip_miles=200,
            planned_date=active_end + timedelta(days=5),
        ),
    )


async def test_list_tools_latest_void_ics_uid_and_dynamic_instruction(
    sqlite_repo: SqliteLedgerRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  """P0-3, P1-1, P1-7, P1-8: list tools, latest void resolution, ICS UID, dynamic TODAY_DATE."""
  fixed_day = date(2026, 12, 30)
  svc = LedgerService(sqlite_repo, today_provider=lambda: fixed_day)
  saved = await svc.save_contract(
      "u_tools",
      LeaseContractInput(
          vehicle_name="2027 Example EV",
          start_date=date(2026, 10, 1),
          end_date=date(2028, 10, 1),
          duration_months=24,
          total_miles_allowed=24_000,
          excess_mile_rate_usd=0.25,
          start_odometer=15,
      ),
  )
  await svc.record_reading(
      "u_tools",
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=1_550,
          reading_date=date(2026, 12, 15),
          note="Typo checkpoint",
      ),
  )

  bundle = build_lease_tools(svc, default_user_id="u_tools")
  contracts_res = await bundle.raw_functions["list_my_contracts"]()
  assert contracts_res["count"] == 1
  assert contracts_res["contracts"][0]["contract_id"] == saved.contract_id

  readings_res = await bundle.raw_functions["list_recent_readings"](saved.contract_id, 5)
  assert readings_res["count"] == 1
  assert readings_res["readings"][0]["reading_miles"] == 1_550

  # Resolve 'latest' alias & pre-validate non-existent reading before HITL confirmation
  resolved = await svc.resolve_target_reading("u_tools", saved.contract_id, "latest")
  assert resolved.reading_miles == 1_550
  void_res = await svc.void_or_correct_reading(
      "u_tools",
      VoidCorrectionInput(
          contract_id=saved.contract_id,
          target_reading_id="latest",
          reason="Fix typo",
          corrected_miles=1_450,
      ),
  )
  assert void_res.voided_reading_id == resolved.reading_id
  assert void_res.replacement_reading_id is not None

  with pytest.raises(ConflictError):
    await svc.resolve_target_reading("u_tools", saved.contract_id, resolved.reading_id)
  with pytest.raises(NotFoundError):
    await svc.resolve_target_reading("u_tools", saved.contract_id, "r_missing")

  # Pre-validation inside tool refuses missing target cleanly without ToolContext pause
  fake_ctx = SimpleNamespace(
      user_id="u_tools",
      function_call_id="fc_1",
      tool_confirmation=None,
      request_confirmation=lambda **_kw: (_ for _ in ()).throw(
          AssertionError("Must not request_confirmation on missing reading!")
      ),
  )
  err = await bundle.raw_functions["void_or_correct_odometer_reading"](
      saved.contract_id, "r_missing", "Typo check", tool_context=fake_ctx
  )
  assert err["status"] == "error"

  # P1-7: ICS UID is never mangled by PiiRedactor
  draft = await bundle.raw_functions["draft_lessor_or_calendar_action"](
      "ics_reminder", saved.contract_id, "Check odo"
  )
  scrubbed_ics = PiiRedactor.scrub_text(draft["artifact_text"])
  assert "[REDACTED_EMAIL]" not in scrubbed_ics
  assert f"UID:milewise-{saved.contract_id}-" in scrubbed_ics

  # P1-8: InstructionProvider evaluates live date per turn
  provider = make_concierge_instruction_provider("America/Los_Angeles")
  monkeypatch.setattr("app.prompts.constitution.today_for_tz", lambda _tz: date(2026, 12, 30))
  text1 = provider(SimpleNamespace())
  monkeypatch.setattr("app.prompts.constitution.today_for_tz", lambda _tz: date(2027, 1, 15))
  text2 = provider(SimpleNamespace())
  assert "2026-12-30" in text1
  assert "2027-01-15" in text2
  assert build_concierge_instruction("America/Los_Angeles").endswith("drafts only).")


def test_image_validator_and_odometer_photo_normalization() -> None:
  """Validate JPEG/PNG magic bytes, reject bad payloads, and normalize km -> miles."""
  img = Image.new("RGB", (64, 32), color=(20, 40, 60))
  buf = io.BytesIO()
  img.save(buf, format="JPEG")
  jpeg_bytes = buf.getvalue()
  assert validate_image_bytes(jpeg_bytes).mime_type == "image/jpeg"

  with pytest.raises(InvalidImageError):
    validate_image_bytes(b"not an image")
  with pytest.raises(PayloadTooLargeError):
    validate_image_bytes(jpeg_bytes + (b"\x00" * (8 * 1024 * 1024)))

  km_norm = normalize_odometer_photo_extraction(
      OdometerPhotoExtraction(
          reading_miles=None,
          raw_value=16_093,
          unit="km",
          confidence="high",
          notes="Digital cluster display",
      )
  )
  assert km_norm.converted_from_km is True
  assert km_norm.reading_miles == 10_000
  assert "km" in km_norm.warning.lower()


async def test_policy_plugin_allows_draft_response_without_persisting_calc_flag() -> None:
  """Draft invocations pass ungrounded-math check for that turn without poisoning future turns."""
  from google.adk.models.llm_response import LlmResponse
  from google.genai import types

  from app.plugins.policy_plugin import FALLBACK_UNGROUNDED_MATH_MESSAGE, MileWisePolicyPlugin

  plugin = MileWisePolicyPlugin()
  state: dict[str, object] = {}
  tool = SimpleNamespace(name="draft_lessor_or_calendar_action")
  ctx = SimpleNamespace(invocation_id="inv_draft_1", state=state)

  await plugin.after_tool_callback(
      tool=tool,  # type: ignore[arg-type]
      tool_args={},
      tool_context=ctx,  # type: ignore[arg-type]
      result={"action_type": "lessor_prebuy_email", "requires_manual_send": True},
  )
  assert state.get("milewise:calc_executed") is None

  draft_resp = LlmResponse(
      content=types.Content(
          role="model",
          parts=[types.Part(text="Manual email draft noting projected 7,000 miles ($1,750.00 penalty).")],
      ),
      partial=False,
  )
  assert (
      await plugin.after_model_callback(
          callback_context=SimpleNamespace(invocation_id="inv_draft_1", state=state),  # type: ignore[arg-type]
          llm_response=draft_resp,
      )
      is None
  )

  blocked_resp = await plugin.after_model_callback(
      callback_context=SimpleNamespace(invocation_id="inv_other_turn", agent_name="c", state=state),  # type: ignore[arg-type]
      llm_response=draft_resp,
  )
  assert blocked_resp is not None
  assert blocked_resp.content.parts[0].text == FALLBACK_UNGROUNDED_MATH_MESSAGE


async def test_v021_confirmation_hints_budget_fields_and_routing_rule(
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """R2 & R4: replace raw ADK confirmation hints, compute remaining budget, enforce Flash routing."""
  raw_adk_hint = (
      "Please approve or reject the tool call save_lease_contract() by responding with a "
      "FunctionResponse with an expected ToolConfirmation payload."
  )
  ev_lease = SimpleNamespace(
      invocation_id="inv_lease",
      actions=SimpleNamespace(
          requested_tool_confirmations={
              "orig_1": SimpleNamespace(hint=raw_adk_hint, payload={}),
          }
      ),
      content=SimpleNamespace(
          parts=[
              SimpleNamespace(
                  function_call=SimpleNamespace(
                      id="conf_1",
                      name="adk_request_confirmation",
                      args={
                          "originalFunctionCall": {
                              "id": "orig_1",
                              "name": "save_lease_contract",
                              "args": {
                                  "vehicle_name": "2028 Example EV (alex@example.com)",
                                  "start_date": "2026-12-30",
                                  "end_date": "2028-12-29",
                                  "total_miles_allowed": 20_000,
                                  "excess_mile_rate_usd": 0.3,
                              },
                          },
                          "toolConfirmation": {"hint": raw_adk_hint, "payload": {}},
                      },
                  )
              )
          ]
      ),
  )
  ev_trip = SimpleNamespace(
      invocation_id="inv_trip",
      actions=SimpleNamespace(requested_tool_confirmations={}),
      content=SimpleNamespace(
          parts=[
              SimpleNamespace(
                  function_call=SimpleNamespace(
                      id="conf_2",
                      name="adk_request_confirmation",
                      args={
                          "originalFunctionCall": {
                              "id": "orig_2",
                              "name": "add_planned_trip",
                              "args": {
                                  "title": "Yosemite",
                                  "trip_miles": 380,
                                  "planned_date": "2027-01-19",
                              },
                          },
                          "toolConfirmation": {
                              "hint": "Respond with FunctionResponse and ToolConfirmation",
                              "payload": {},
                          },
                      },
                  )
              )
          ]
      ),
  )

  pending = extract_pending_confirmations([ev_lease, ev_trip])
  assert len(pending) == 2
  for item in pending:
    assert "FunctionResponse" not in item["hint"]
    assert "ToolConfirmation" not in item["hint"]
    assert "\u2014" not in item["hint"]
  assert "20,000 mi" in pending[0]["hint"]
  assert "$0.30/mi" in pending[0]["hint"]
  assert "[REDACTED_EMAIL]" in pending[0]["hint"]
  assert "Yosemite (380 mi on 2027-01-19)" in pending[1]["hint"]

  # R4: deterministic remaining miles and monthly/daily budget fields + prompt routing rule
  today = date(2026, 12, 30)
  svc = LedgerService(sqlite_repo, today_provider=lambda: today)
  saved = await svc.save_contract(
      "u_budget",
      LeaseContractInput(
          vehicle_name="2027 Budget EV",
          start_date=today - timedelta(days=100),
          end_date=today + timedelta(days=630),
          duration_months=24,
          total_miles_allowed=24_000,
          excess_mile_rate_usd=0.25,
          start_odometer=0,
      ),
  )
  await svc.record_reading(
      "u_budget",
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=3_300,
          reading_date=today,
      ),
  )
  proj = await svc.calculate_projection("u_budget", saved.contract_id, as_of_date=today)
  assert proj.remaining_miles_allowed == 20_700.0
  assert proj.remaining_daily_budget_miles == round(20_700.0 / 630, 2)
  assert proj.remaining_monthly_budget_miles == round(20_700.0 / (630 / 30.4375), 2)

  concierge_prompt = build_concierge_instruction("America/Los_Angeles")
  assert "do NOT delegate these to" in concierge_prompt
  assert "calculate_mileage_projection" in concierge_prompt
