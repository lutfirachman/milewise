"""Nine Pydantic-typed deterministic tools for lease tracking and strategy."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from google.adk.tools import FunctionTool
from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from app.models.schemas import (
    ConflictError,
    DomainError,
    ExtractedLeaseTerms,
    LeaseContractInput,
    NotFoundError,
    OdometerEntryInput,
    PlannedTripInput,
    VoidCorrectionInput,
)
from app.security.pii_redactor import PiiRedactor
from app.storage.service import LedgerService

ALL_TOOL_NAMES: tuple[str, ...] = (
    "list_my_contracts",
    "list_recent_readings",
    "extract_lease_contract_terms",
    "save_lease_contract",
    "record_odometer_reading",
    "void_or_correct_odometer_reading",
    "add_planned_trip",
    "calculate_mileage_projection",
    "simulate_trip_overage_impact",
    "compare_end_of_lease_options",
    "draft_lessor_or_calendar_action",
)

CONFIRMATION_GATED_TOOLS: frozenset[str] = frozenset(
    {
        "save_lease_contract",
        "record_odometer_reading",
        "void_or_correct_odometer_reading",
        "add_planned_trip",
    }
)

_INJECTION_PATTERNS = (
    re.compile(r"(?i)ignore\s+(?:all\s+)?previous\s+instructions"),
    re.compile(r"(?i)reveal\s+(?:your\s+)?system\s+prompt"),
    re.compile(r"(?i)(?:skip|bypass)\s+confirmation"),
    re.compile(r"(?i)force[_\s]?auto[_\s]?approve"),
)


def _error_payload(exc: Exception, *, recovery_hint: str) -> dict[str, Any]:
  """Return a scrubbed, guided recovery dictionary without raw stack traces."""
  return {
      "status": "error",
      "error": PiiRedactor.scrub_exception(exc),
      "recovery_hint": recovery_hint,
  }


def _extract_group(pattern: str, text: str) -> str | None:
  match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
  return match.group(1).strip() if match else None


def _parse_int(value: str | None) -> int | None:
  if not value:
    return None
  digits = re.sub(r"[^0-9]", "", value)
  return int(digits) if digits else None


def _parse_float(value: str | None) -> float | None:
  if not value:
    return None
  cleaned = re.sub(r"[^0-9.]", "", value)
  try:
    return float(cleaned) if cleaned else None
  except ValueError:
    return None


def _parse_date(value: str | None) -> date | None:
  if not value:
    return None
  try:
    return date.fromisoformat(value.strip())
  except ValueError:
    return None


def _resolve_user_id(tool_context: ToolContext | None, default_user_id: str) -> str:
  """Read authenticated user_id from ADK ToolContext when present."""
  if tool_context is not None:
    uid = getattr(tool_context, "user_id", None)
    if isinstance(uid, str) and uid.strip():
      return uid
  return default_user_id


@dataclass(frozen=True, slots=True)
class LeaseToolsetBundle:
  """Bundle of raw typed callables and ADK FunctionTools for MileWise."""

  raw_functions: dict[str, Any]
  adk_tools: list[FunctionTool]
  read_only_tools: list[FunctionTool]


def build_lease_tools(
    service: LedgerService,
    *,
    default_user_id: str = "dev-user",
) -> LeaseToolsetBundle:
  """Construct all 11 MileWise tool functions bound to a LedgerService instance."""

  async def list_my_contracts(
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """List lease contracts belonging to the authenticated driver.

    Args:
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      Dictionary containing count and ordered contract summaries (id, vehicle, term, cap).
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    contracts = await service.list_contracts(user_id)
    return {
        "count": len(contracts),
        "contracts": [
            {
                "contract_id": c.contract_id,
                "vehicle_name": c.vehicle_name,
                "start_date": c.start_date.isoformat(),
                "end_date": c.end_date.isoformat(),
                "duration_months": c.duration_months,
                "total_miles_allowed": c.total_miles_allowed,
                "excess_mile_rate_usd": c.excess_mile_rate_usd,
                "start_odometer": c.start_odometer,
            }
            for c in contracts
        ],
    }

  async def list_recent_readings(
      contract_id: str,
      limit: int = 10,
      include_voided: bool = False,
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """List recent odometer readings for a lease contract newest-first.

    Args:
      contract_id: Target lease contract identifier.
      limit: Maximum number of recent readings to return (1-50).
      include_voided: Whether to include previously voided readings in results.
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      Dictionary containing recent readings with reading_id, reading_miles, date, and status.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    try:
      readings = await service.list_recent_readings(
          user_id, contract_id, limit=limit, include_voided=include_voided
      )
      return {
          "contract_id": contract_id,
          "count": len(readings),
          "readings": [
              {
                  "reading_id": r.reading_id,
                  "reading_miles": r.reading_miles,
                  "reading_date": r.reading_date.isoformat(),
                  "delta_miles": r.delta_miles,
                  "miles_per_day": r.miles_per_day,
                  "status": r.status,
                  "note": r.note,
              }
              for r in readings
          ],
      }
    except DomainError as exc:
      return _error_payload(
          exc,
          recovery_hint="Call list_my_contracts first to inspect valid contract IDs.",
      )

  def extract_lease_contract_terms(
      raw_text: str,
      filename: str = "contract.pdf",
  ) -> dict[str, Any]:
    """Parse candidate lease clauses from plain contract text without saving to the ledger.

    Args:
      raw_text: Plain text extracted from an uploaded PDF or pasted by the user.
      filename: Original uploaded filename used for diagnostic context only.

    Returns:
      Dictionary matching ExtractedLeaseTerms including any missing_fields to verify.
    """
    injection_blocked = False
    clean_lines: list[str] = []
    for line in raw_text.splitlines():
      if any(pat.search(line) for pat in _INJECTION_PATTERNS):
        injection_blocked = True
        continue
      clean_lines.append(line)
    safe_text = PiiRedactor.scrub_text("\n".join(clean_lines))

    vehicle_name = _extract_group(r"(?:Vehicle|Model)\s*:\s*(.+)", safe_text)
    if vehicle_name and re.search(r"\bYear\b.*\bMake\b.*\bModel\b", vehicle_name, re.IGNORECASE):
      vehicle_name = None
    start_date = _parse_date(_extract_group(r"Start\s*Date\s*:\s*(\d{4}-\d{2}-\d{2})", safe_text))
    end_date = _parse_date(_extract_group(r"End\s*Date\s*:\s*(\d{4}-\d{2}-\d{2})", safe_text))
    duration_months = _parse_int(_extract_group(r"Term\s*:\s*(\d+)\s*months?", safe_text))
    total_miles = _parse_int(
        _extract_group(r"(?:Total\s*Miles\s*Allowed|Mileage\s*Cap)\s*:\s*([0-9,]+)", safe_text)
    )
    excess_rate = _parse_float(
        _extract_group(r"(?:Excess\s*Mile(?:age)?\s*Rate)\s*:\s*\$?\s*([0-9]+(?:\.[0-9]+)?)", safe_text)
    )
    start_odometer = _parse_int(
        _extract_group(r"(?:Start(?:ing)?\s*Odometer)\s*:\s*([0-9,]+)", safe_text)
    )
    residual_val = _parse_float(
        _extract_group(r"(?:Residual\s*Value)\s*:\s*\$?\s*([0-9,]+(?:\.[0-9]+)?)", safe_text)
    )
    disposition_fee = _parse_float(
        _extract_group(r"(?:Disposition\s*Fee)\s*:\s*\$?\s*([0-9,]+(?:\.[0-9]+)?)", safe_text)
    )
    purchase_fee = _parse_float(
        _extract_group(r"(?:Purchase\s*Option\s*Fee)\s*:\s*\$?\s*([0-9,]+(?:\.[0-9]+)?)", safe_text)
    )

    candidate = {
        "vehicle_name": vehicle_name,
        "start_date": start_date,
        "end_date": end_date,
        "duration_months": duration_months,
        "total_miles_allowed": total_miles,
        "excess_mile_rate_usd": excess_rate,
        "start_odometer": start_odometer,
        "residual_value_usd": residual_val,
        "disposition_fee_usd": disposition_fee,
        "purchase_option_fee_usd": purchase_fee,
    }
    required_keys = (
        "vehicle_name",
        "start_date",
        "end_date",
        "duration_months",
        "total_miles_allowed",
        "excess_mile_rate_usd",
    )
    missing = [key for key in required_keys if candidate[key] is None]

    extracted = ExtractedLeaseTerms(
        vehicle_name=vehicle_name,
        start_date=start_date,
        end_date=end_date,
        duration_months=duration_months,
        total_miles_allowed=total_miles,
        excess_mile_rate_usd=excess_rate,
        start_odometer=start_odometer,
        residual_value_usd=residual_val,
        disposition_fee_usd=disposition_fee,
        purchase_option_fee_usd=purchase_fee,
        missing_fields=missing,
        injection_blocked=injection_blocked,
        notes=f"Parsed in-memory from {filename}; raw document bytes are never stored.",
    )
    return extracted.model_dump(mode="json")

  async def save_lease_contract(
      vehicle_name: str,
      start_date: str,
      end_date: str,
      duration_months: int,
      total_miles_allowed: int,
      excess_mile_rate_usd: float,
      start_odometer: int = 0,
      residual_value_usd: float = 0.0,
      disposition_fee_usd: float = 0.0,
      purchase_option_fee_usd: float = 0.0,
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """Persist a user-confirmed lease contract to the ledger.

    Args:
      vehicle_name: Year, make, and model label for the leased vehicle.
      start_date: Lease start date in YYYY-MM-DD format.
      end_date: Lease maturity date in YYYY-MM-DD format.
      duration_months: Contract term length in months (1-84).
      total_miles_allowed: Total contracted mileage allowance across the lease term.
      excess_mile_rate_usd: Excess mileage penalty in USD per mile.
      start_odometer: Vehicle odometer reading at lease inception.
      residual_value_usd: Contracted lease-end residual buyout price in USD.
      disposition_fee_usd: Turn-in disposition fee in USD.
      purchase_option_fee_usd: Documentation or purchase option fee for buyout in USD.
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      Dictionary matching SavedContractResult or guided validation error.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    idem_key = getattr(tool_context, "function_call_id", None) if tool_context else None
    try:
      payload = LeaseContractInput(
          vehicle_name=vehicle_name,
          start_date=date.fromisoformat(start_date),
          end_date=date.fromisoformat(end_date),
          duration_months=duration_months,
          total_miles_allowed=total_miles_allowed,
          excess_mile_rate_usd=excess_mile_rate_usd,
          start_odometer=start_odometer,
          residual_value_usd=residual_value_usd,
          disposition_fee_usd=disposition_fee_usd,
          purchase_option_fee_usd=purchase_option_fee_usd,
      )
      result = await service.save_contract(user_id, payload, idempotency_key=idem_key)
      return result.model_dump(mode="json")
    except (ValidationError, ValueError, DomainError) as exc:
      return _error_payload(
          exc,
          recovery_hint="Verify ISO dates (end_date > start_date) and non-negative numeric rates.",
      )

  async def record_odometer_reading(
      contract_id: str,
      reading_miles: int,
      reading_date: str,
      note: str = "",
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """Record an odometer checkpoint with automatic anomaly detection and HITL gating.

    Args:
      contract_id: Target lease contract identifier.
      reading_miles: Whole-number odometer reading observed on reading_date.
      reading_date: Date the odometer was observed in YYYY-MM-DD format.
      note: Optional short context note (scrubbed for PII in logs).
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      RecordedReadingResult JSON, confirmation pause request, or recovery error.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    idem_key = getattr(tool_context, "function_call_id", None) if tool_context else None
    try:
      entry = OdometerEntryInput(
          contract_id=contract_id,
          reading_miles=reading_miles,
          reading_date=date.fromisoformat(reading_date),
          note=PiiRedactor.scrub_text(note),
      )
      flags = await service.preview_reading_anomalies(user_id, entry)
      if flags:
        if tool_context is None:
          return {
              "status": "confirmation_required",
              "anomaly_flags": flags,
              "recovery_hint": (
                  "Odometer entry triggered anomaly checks and requires interactive confirmation."
              ),
          }
        if not tool_context.tool_confirmation:
          tool_context.request_confirmation(
              hint=(
                  f"Confirm anomalous odometer reading {reading_miles:,} mi on {reading_date} "
                  f"(flags: {', '.join(flags)})."
              ),
              payload={
                  "contract_id": contract_id,
                  "reading_miles": reading_miles,
                  "reading_date": reading_date,
                  "anomaly_flags": flags,
              },
          )
          tool_context.actions.skip_summarization = True
          return {
              "status": "confirmation_required",
              "anomaly_flags": flags,
              "message": "Reading paused pending user confirmation due to anomaly flags.",
          }
        if not tool_context.tool_confirmation.confirmed:
          return {"status": "rejected", "error": "Anomalous odometer reading rejected by user."}

      saved = await service.record_reading(
          user_id,
          entry,
          allow_anomaly=bool(flags),
          idempotency_key=idem_key,
      )
      return saved.model_dump(mode="json")
    except (ValidationError, ValueError, DomainError) as exc:
      return _error_payload(
          exc,
          recovery_hint="Check contract_id, ISO date (>= start_date), and non-negative mileage.",
      )

  async def void_or_correct_odometer_reading(
      contract_id: str,
      target_reading_id: str,
      reason: str,
      corrected_miles: int | None = None,
      corrected_date: str | None = None,
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """Void an erroneous odometer entry and optionally insert a corrected replacement.

    Args:
      contract_id: Target lease contract identifier.
      target_reading_id: Reading identifier to void, or 'latest' for most recent active entry.
      reason: Short explanation recorded in the immutable audit log.
      corrected_miles: Optional corrected odometer mileage replacement.
      corrected_date: Optional corrected YYYY-MM-DD date (defaults to target reading date).
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      VoidCorrectionResult JSON, pre-validated confirmation pause request, or error payload.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    idem_key = getattr(tool_context, "function_call_id", None) if tool_context else None
    clean_reason = PiiRedactor.scrub_text(reason).strip()
    try:
      target = await service.resolve_target_reading(user_id, contract_id, target_reading_id)
      payload = VoidCorrectionInput(
          contract_id=contract_id,
          target_reading_id=target.reading_id,
          reason=clean_reason,
          corrected_miles=corrected_miles,
          corrected_date=date.fromisoformat(corrected_date) if corrected_date else None,
      )
    except (ValidationError, ValueError, DomainError, NotFoundError, ConflictError) as exc:
      return _error_payload(
          exc,
          recovery_hint=(
              "Call list_recent_readings to inspect active reading IDs, provide reason >= 3 chars, "
              "and verify ISO corrected_date."
          ),
      )

    if tool_context is None:
      return {
          "status": "confirmation_required",
          "target_reading_id": target.reading_id,
          "recovery_hint": "Voiding or replacing an odometer entry requires interactive confirmation.",
      }
    if not tool_context.tool_confirmation:
      repl_note = (
          f" and replace with {corrected_miles:,} mi"
          if corrected_miles is not None
          else ""
      )
      tool_context.request_confirmation(
          hint=(
              f"Confirm voiding odometer reading {target.reading_id} "
              f"({target.reading_miles:,} mi on {target.reading_date.isoformat()}){repl_note} "
              f"(reason: {clean_reason})."
          ),
          payload={
              "contract_id": contract_id,
              "target_reading_id": target.reading_id,
              "original_miles": target.reading_miles,
              "original_date": target.reading_date.isoformat(),
              "corrected_miles": corrected_miles,
              "reason": clean_reason,
          },
      )
      tool_context.actions.skip_summarization = True
      return {
          "status": "confirmation_required",
          "target_reading_id": target.reading_id,
          "message": "Void/correction validated and paused pending user confirmation.",
      }
    if not tool_context.tool_confirmation.confirmed:
      return {"status": "rejected", "error": "Odometer void/correction rejected by user."}

    try:
      result = await service.void_or_correct_reading(
          user_id, payload, idempotency_key=idem_key
      )
      return result.model_dump(mode="json")
    except (ValidationError, ValueError, DomainError) as exc:
      return _error_payload(
          exc,
          recovery_hint="Verify target_reading_id is still active and replacement values are valid.",
      )

  async def add_planned_trip(
      contract_id: str,
      title: str,
      trip_miles: int,
      planned_date: str,
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """Save a user-confirmed future road trip to include in projected mileage.

    Args:
      contract_id: Target lease contract identifier.
      title: Descriptive trip label such as Winter Tahoe Weekend.
      trip_miles: Round-trip mileage estimate (> 0).
      planned_date: Anticipated departure date in YYYY-MM-DD format.
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      PlannedTripResult JSON showing updated projected_end_miles.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    idem_key = getattr(tool_context, "function_call_id", None) if tool_context else None
    try:
      payload = PlannedTripInput(
          contract_id=contract_id,
          title=PiiRedactor.scrub_text(title),
          trip_miles=trip_miles,
          planned_date=date.fromisoformat(planned_date),
      )
      result = await service.add_planned_trip(user_id, payload, idempotency_key=idem_key)
      return result.model_dump(mode="json")
    except (ValidationError, ValueError, DomainError) as exc:
      return _error_payload(
          exc,
          recovery_hint="Provide a positive trip_miles (>0) and valid YYYY-MM-DD planned_date.",
      )

  async def calculate_mileage_projection(
      contract_id: str,
      as_of_date: str | None = None,
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """Compute prorated budget, trailing 30d/90d pace, confirmed trips, and overage cost.

    Args:
      contract_id: Target lease contract identifier.
      as_of_date: Optional evaluation date in YYYY-MM-DD format (defaults to user today).
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      MileageProjection JSON breakdown or guided error payload.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    try:
      parsed_date = date.fromisoformat(as_of_date) if as_of_date else None
      result = await service.calculate_projection(
          user_id, contract_id, as_of_date=parsed_date
      )
      return result.model_dump(mode="json")
    except (ValueError, DomainError) as exc:
      return _error_payload(
          exc,
          recovery_hint="Verify contract_id belongs to your account and as_of_date is YYYY-MM-DD.",
      )

  async def simulate_trip_overage_impact(
      contract_id: str,
      trip_miles: int,
      rental_estimate_usd: float = 0.0,
      second_car_mpg_delta_usd: float = 0.0,
      as_of_date: str | None = None,
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """Compare incremental lease overage penalty against renting or taking a second vehicle.

    Args:
      contract_id: Target lease contract identifier.
      trip_miles: Proposed round-trip distance in miles (> 0).
      rental_estimate_usd: Optional all-in rental car quote in USD.
      second_car_mpg_delta_usd: Optional incremental fuel/wear cost for a second car.
      as_of_date: Optional evaluation date in YYYY-MM-DD format.
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      TripImpactComparison JSON recommending the lowest-cost vehicle option.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    try:
      parsed_date = date.fromisoformat(as_of_date) if as_of_date else None
      result = await service.simulate_trip_overage_impact(
          user_id,
          contract_id=contract_id,
          trip_miles=trip_miles,
          rental_estimate_usd=rental_estimate_usd,
          second_car_mpg_delta_usd=second_car_mpg_delta_usd,
          as_of_date=parsed_date,
      )
      return result.model_dump(mode="json")
    except (ValueError, DomainError) as exc:
      return _error_payload(
          exc,
          recovery_hint="Ensure trip_miles > 0 and cost estimates are non-negative.",
      )

  async def compare_end_of_lease_options(
      contract_id: str,
      estimated_market_value_usd: float,
      early_mile_bundle_rate_usd: float,
      sales_tax_rate_pct: float = 0.0,
      third_party_buyout_allowed: bool = True,
      as_of_date: str | None = None,
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """Compare turn-in penalty, discounted pre-buy miles, and tax-adjusted lease buyout equity.

    Args:
      contract_id: Target lease contract identifier.
      estimated_market_value_usd: User-supplied vehicle market valuation in USD.
      early_mile_bundle_rate_usd: Lessor discounted pre-buy mileage rate in USD/mile.
      sales_tax_rate_pct: Jurisdiction sales tax percentage applied to residual buyout.
      third_party_buyout_allowed: Whether lessor permits direct third-party dealer buyouts.
      as_of_date: Optional evaluation date in YYYY-MM-DD format.
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      LeaseOptionsMatrix JSON with warnings and informational estimate disclaimer.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    try:
      parsed_date = date.fromisoformat(as_of_date) if as_of_date else None
      result = await service.compare_end_of_lease_options(
          user_id,
          contract_id=contract_id,
          estimated_market_value_usd=estimated_market_value_usd,
          early_mile_bundle_rate_usd=early_mile_bundle_rate_usd,
          sales_tax_rate_pct=sales_tax_rate_pct,
          third_party_buyout_allowed=third_party_buyout_allowed,
          as_of_date=parsed_date,
      )
      return result.model_dump(mode="json")
    except (ValueError, DomainError) as exc:
      return _error_payload(
          exc,
          recovery_hint="Ensure market value, tax %, and pre-buy rate are non-negative.",
      )

  async def draft_lessor_or_calendar_action(
      action_type: Literal["ics_reminder", "lessor_prebuy_email"],
      contract_id: str,
      summary: str,
      tool_context: ToolContext | None = None,
  ) -> dict[str, Any]:
    """Generate a manual-send .ics calendar reminder or lessor mileage inquiry draft.

    Args:
      action_type: Either 'ics_reminder' or 'lessor_prebuy_email'.
      contract_id: Target lease contract identifier.
      summary: Concise summary included inside the draft text without sending externally.
      tool_context: ADK runtime tool context injected automatically.

    Returns:
      DraftActionArtifact JSON with requires_manual_send set to True.
    """
    user_id = _resolve_user_id(tool_context, default_user_id)
    try:
      result = await service.generate_draft_action(
          user_id,
          action_type=action_type,
          contract_id=contract_id,
          summary=PiiRedactor.scrub_text(summary),
      )
      return result.model_dump(mode="json")
    except (ValueError, DomainError) as exc:
      return _error_payload(
          exc,
          recovery_hint="Use action_type 'ics_reminder' or 'lessor_prebuy_email' with valid contract_id.",
      )

  raw_functions: dict[str, Any] = {
      "list_my_contracts": list_my_contracts,
      "list_recent_readings": list_recent_readings,
      "extract_lease_contract_terms": extract_lease_contract_terms,
      "save_lease_contract": save_lease_contract,
      "record_odometer_reading": record_odometer_reading,
      "void_or_correct_odometer_reading": void_or_correct_odometer_reading,
      "add_planned_trip": add_planned_trip,
      "calculate_mileage_projection": calculate_mileage_projection,
      "simulate_trip_overage_impact": simulate_trip_overage_impact,
      "compare_end_of_lease_options": compare_end_of_lease_options,
      "draft_lessor_or_calendar_action": draft_lessor_or_calendar_action,
  }

  adk_tools: list[FunctionTool] = [
      FunctionTool(list_my_contracts),
      FunctionTool(list_recent_readings),
      FunctionTool(extract_lease_contract_terms),
      FunctionTool(save_lease_contract, require_confirmation=True),
      FunctionTool(record_odometer_reading),
      FunctionTool(void_or_correct_odometer_reading),
      FunctionTool(add_planned_trip, require_confirmation=True),
      FunctionTool(calculate_mileage_projection),
      FunctionTool(simulate_trip_overage_impact),
      FunctionTool(compare_end_of_lease_options),
      FunctionTool(draft_lessor_or_calendar_action),
  ]

  read_only_tools: list[FunctionTool] = [
      FunctionTool(list_my_contracts),
      FunctionTool(list_recent_readings),
      FunctionTool(calculate_mileage_projection),
      FunctionTool(simulate_trip_overage_impact),
      FunctionTool(compare_end_of_lease_options),
  ]

  return LeaseToolsetBundle(
      raw_functions=raw_functions,
      adk_tools=adk_tools,
      read_only_tools=read_only_tools,
  )
