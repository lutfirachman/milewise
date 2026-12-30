"""Shared LedgerService enforcing domain math, anomaly detection, and invariants."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.models.schemas import (
  AuditEvent,
  ConflictError,
  DraftActionArtifact,
  LeaseContract,
  LeaseContractInput,
  LeaseOptionsMatrix,
  MileageProjection,
  NotFoundError,
  OdometerEntryInput,
  OdometerReading,
  PlannedTrip,
  PlannedTripInput,
  PlannedTripResult,
  RecordedReadingResult,
  SavedContractResult,
  TripImpactComparison,
  ValidationDomainError,
  VoidCorrectionInput,
  VoidCorrectionResult,
)

from .repository import LedgerRepository

DAILY_SPIKE_MILES = 300.0
PACE_OUTLIER_MULTIPLIER = 3.0
PACE_OUTLIER_MIN_READINGS = 3
STALE_READING_DAYS = 30
MIN_TRAILING_WINDOW_SPAN_DAYS = 14


def today_for_tz(tz_name: str = "America/Los_Angeles") -> date:
  """Return current calendar date localized to user's IANA timezone."""
  return datetime.now(UTC).astimezone(ZoneInfo(tz_name)).date()


def _sorted_readings_asc(readings: list[OdometerReading]) -> list[OdometerReading]:
  """Sort non-voided readings chronologically ascending."""
  return sorted(readings, key=lambda r: (r.reading_date, r.created_at))


def _is_adjacent_digit_transposition(
    *,
    prev_miles: int,
    new_miles: int,
    expected_delta: float,
) -> bool:
  """Detect swapped adjacent digits (e.g., 14,820 -> 18,420) inflating a reading."""
  delta = new_miles - prev_miles
  abnormal_threshold = max(1_000.0, 3.0 * max(expected_delta, 100.0))
  if delta <= abnormal_threshold:
    return False
  digits = str(new_miles)
  if len(digits) < 3:
    return False
  plausible_ceiling = max(1_000.0, 2.0 * max(expected_delta, 100.0))
  for idx in range(len(digits) - 1):
    if digits[idx] == digits[idx + 1]:
      continue
    swapped_str = digits[:idx] + digits[idx + 1] + digits[idx] + digits[idx + 2 :]
    swapped = int(swapped_str)
    if 0 <= (swapped - prev_miles) <= plausible_ceiling:
      return True
  return False


def detect_anomalies(
    *,
    contract: LeaseContract,
    active_readings: list[OdometerReading],
    reading_miles: int,
    reading_date: date,
    today_date: date | None = None,
) -> tuple[list[str], int, int, float]:
  """Evaluate backwards, future-date, spike, 3x pace, and transposition checks atomically.

  Returns:
    Tuple of (anomaly_flags, delta_miles, days_since_last, miles_per_day).
  """
  if reading_date < contract.start_date:
    raise ValidationDomainError(
        f"reading_date ({reading_date}) cannot precede contract start_date ({contract.start_date})."
    )
  if today_date is not None and reading_date > (today_date + timedelta(days=1)):
    raise ValidationDomainError(
        f"reading_date ({reading_date}) cannot be in the future beyond {today_date + timedelta(days=1)}."
    )

  ordered = _sorted_readings_asc(active_readings)
  # Compare against the latest checkpoint on or before reading_date (fallback contract start).
  prior = [r for r in ordered if r.reading_date <= reading_date]
  subsequent = [r for r in ordered if r.reading_date > reading_date]
  if prior:
    prev = prior[-1]
    prev_miles = prev.reading_miles
    prev_date = prev.reading_date
  else:
    prev_miles = contract.start_odometer
    prev_date = contract.start_date

  delta_miles = reading_miles - prev_miles
  days_since_last = max(0, (reading_date - prev_date).days)
  effective_days = max(1, days_since_last)
  miles_per_day = round(delta_miles / effective_days, 2)

  flags: list[str] = []
  if reading_miles < contract.start_odometer or delta_miles < 0:
    flags.append("backwards_reading")
  elif subsequent and reading_miles > subsequent[0].reading_miles:
    flags.append("backwards_reading")

  if delta_miles > 0 and (
      (days_since_last == 0 and delta_miles > DAILY_SPIKE_MILES)
      or (days_since_last >= 1 and (delta_miles / days_since_last) > DAILY_SPIKE_MILES)
  ):
    flags.append("daily_spike")

  # Compute baseline trailing pace across prior history for 3x outlier & transposition checks.
  if prior:
    first_anchor_miles = contract.start_odometer
    first_anchor_date = contract.start_date
    total_prior_days = max(1, (prev_date - first_anchor_date).days)
    trailing_pace = max(0.0, (prev_miles - first_anchor_miles) / total_prior_days)
  else:
    total_contract_days = max(1, (contract.end_date - contract.start_date).days)
    trailing_pace = contract.total_miles_allowed / total_contract_days

  if (
      len(ordered) >= PACE_OUTLIER_MIN_READINGS
      and trailing_pace > 0.0
      and delta_miles > 150
      and (delta_miles / effective_days) > (PACE_OUTLIER_MULTIPLIER * trailing_pace)
  ):
    flags.append("pace_outlier_3x")

  if delta_miles > 0 and _is_adjacent_digit_transposition(
      prev_miles=prev_miles,
      new_miles=reading_miles,
      expected_delta=trailing_pace * effective_days,
  ):
    flags.append("adjacent_digit_transposition")

  return flags, delta_miles, days_since_last, miles_per_day


def _dedupe_daily_readings(ordered_readings: list[OdometerReading]) -> list[OdometerReading]:
  """Collapse multiple readings on the same date, retaining the highest mileage point."""
  by_date: dict[date, OdometerReading] = {}
  for reading in ordered_readings:
    prev = by_date.get(reading.reading_date)
    if prev is None or reading.reading_miles >= prev.reading_miles:
      by_date[reading.reading_date] = reading
  return [by_date[d] for d in sorted(by_date)]


def _compute_trailing_pace(
    contract: LeaseContract,
    ordered_readings: list[OdometerReading],
    daily_budget: float,
) -> tuple[float, str]:
  """Compute trailing 30d/90d pace requiring a minimum span before trusting short windows."""
  if not ordered_readings:
    return (
        daily_budget,
        "No odometer readings logged yet; projection uses contract daily budget.",
    )

  daily_points = _dedupe_daily_readings(ordered_readings)
  latest = daily_points[-1]

  cutoff_30 = latest.reading_date - timedelta(days=30)
  in_30 = [r for r in daily_points if r.reading_date >= cutoff_30]
  if len(in_30) >= 2:
    baseline = in_30[0]
    span_30 = (latest.reading_date - baseline.reading_date).days
    if span_30 >= MIN_TRAILING_WINDOW_SPAN_DAYS:
      return max(0.0, (latest.reading_miles - baseline.reading_miles) / span_30), ""

  cutoff_90 = latest.reading_date - timedelta(days=90)
  in_90 = [r for r in daily_points if r.reading_date >= cutoff_90]
  if len(in_90) >= 2:
    baseline = in_90[0]
    span_90 = (latest.reading_date - baseline.reading_date).days
    if span_90 >= MIN_TRAILING_WINDOW_SPAN_DAYS:
      return max(0.0, (latest.reading_miles - baseline.reading_miles) / span_90), ""

  # Fallback to contract start baseline (prevents short-span 1-day check-in spikes from skewing pace).
  days = max(1, (latest.reading_date - contract.start_date).days)
  notice = (
      "Fewer than 2 odometer readings spaced >=14 days apart in recent windows; "
      "trailing pace uses contract start baseline."
      if len(daily_points) < 2
      else ""
  )
  return max(0.0, (latest.reading_miles - contract.start_odometer) / days), notice


def compute_projection_from_state(
    *,
    contract: LeaseContract,
    readings: list[OdometerReading],
    planned_trips: list[PlannedTrip],
    as_of_date: date,
) -> MileageProjection:
  """Pure deterministic calculation of prorated budget, trailing pace, and overage."""
  total_days = max(1, (contract.end_date - contract.start_date).days)
  effective_as_of = min(max(as_of_date, contract.start_date), contract.end_date)
  elapsed_days = max(0, min(total_days, (effective_as_of - contract.start_date).days))
  remaining_days = max(0, min(total_days, (contract.end_date - effective_as_of).days))
  daily_budget = contract.total_miles_allowed / total_days
  prorated_allowance = contract.total_miles_allowed * (elapsed_days / total_days)

  ordered = _sorted_readings_asc([r for r in readings if r.status != "voided"])
  if ordered:
    latest = ordered[-1]
    miles_driven = max(0, latest.reading_miles - contract.start_odometer)
    days_since_last = max(0, (as_of_date - latest.reading_date).days)
  else:
    miles_driven = 0
    days_since_last = max(0, (effective_as_of - contract.start_date).days)

  trailing_pace, notice = _compute_trailing_pace(contract, ordered, daily_budget)
  baseline_projected = miles_driven + (trailing_pace * remaining_days)

  future_planned = sum(
      t.trip_miles
      for t in planned_trips
      if t.status == "planned" and effective_as_of <= t.planned_date <= contract.end_date
  )
  projected_end = baseline_projected + future_planned
  overage_miles = max(0.0, projected_end - contract.total_miles_allowed)
  overage_cost = overage_miles * contract.excess_mile_rate_usd
  remaining_miles_allowed = max(0.0, float(contract.total_miles_allowed - miles_driven))
  remaining_daily_budget = (
      (remaining_miles_allowed / remaining_days) if remaining_days > 0 else 0.0
  )
  remaining_monthly_budget = (
      (remaining_miles_allowed / (remaining_days / 30.4375)) if remaining_days > 0 else 0.0
  )

  if not ordered:
    status = "over_cap" if future_planned > contract.total_miles_allowed else "on_track"
  elif projected_end > contract.total_miles_allowed:
    status: Literal["on_track", "caution", "over_cap"] = "over_cap"
  elif projected_end >= (0.90 * contract.total_miles_allowed):
    status = "caution"
  else:
    status = "on_track"

  return MileageProjection(
      contract_id=contract.contract_id,
      as_of_date=as_of_date,
      status=status,
      miles_driven=miles_driven,
      total_days=total_days,
      elapsed_days=elapsed_days,
      remaining_days=remaining_days,
      prorated_allowance_miles=round(prorated_allowance, 2),
      daily_budget_miles=round(daily_budget, 2),
      trailing_daily_pace=round(trailing_pace, 2),
      baseline_projected_miles=round(baseline_projected, 2),
      future_planned_miles=future_planned,
      projected_end_miles=round(projected_end, 2),
      projected_overage_miles=round(overage_miles, 2),
      estimated_overage_cost_usd=round(overage_cost, 2),
      is_stale_reading=days_since_last > STALE_READING_DAYS,
      days_since_last_reading=days_since_last,
      readings_count=len(ordered),
      notice=notice,
      remaining_miles_allowed=round(remaining_miles_allowed, 2),
      remaining_daily_budget_miles=round(remaining_daily_budget, 2),
      remaining_monthly_budget_miles=round(remaining_monthly_budget, 2),
  )


class LedgerService:
  """Orchestrates persistence and deterministic financial math per user_id."""

  def __init__(
      self,
      repo: LedgerRepository,
      default_timezone: str = "America/Los_Angeles",
      *,
      today_provider: Callable[[], date] | None = None,
  ) -> None:
    self._repo = repo
    self._default_timezone = default_timezone
    self._today = today_provider or (lambda: today_for_tz(self._default_timezone))

  async def list_contracts(self, user_id: str) -> list[LeaseContract]:
    """List lease contracts belonging strictly to user_id."""
    return await self._repo.list_contracts(user_id)

  async def list_recent_readings(
      self,
      user_id: str,
      contract_id: str,
      *,
      limit: int = 10,
      include_voided: bool = False,
  ) -> list[OdometerReading]:
    """List chronological odometer readings newest-first for user_id/contract_id."""
    contract = await self._repo.get_contract(user_id, contract_id)
    if contract is None:
      raise NotFoundError(f"Contract '{contract_id}' not found.")
    readings = await self._repo.list_readings(
        user_id, contract_id, include_voided=include_voided
    )
    ordered = sorted(readings, key=lambda r: (r.reading_date, r.created_at), reverse=True)
    return ordered[: max(1, min(limit, 50))]

  async def resolve_target_reading(
      self,
      user_id: str,
      contract_id: str,
      target_reading_id: str,
  ) -> OdometerReading:
    """Resolve an active reading ID or 'latest' alias and validate before HITL confirmation."""
    contract = await self._repo.get_contract(user_id, contract_id)
    if contract is None:
      raise NotFoundError(f"Contract '{contract_id}' not found.")
    all_readings = await self._repo.list_readings(
        user_id, contract_id, include_voided=True
    )
    active = _sorted_readings_asc([r for r in all_readings if r.status != "voided"])
    alias = target_reading_id.strip().lower()
    if alias in {"latest", "last", "most_recent", "recent"}:
      if not active:
        raise NotFoundError(f"Contract '{contract_id}' has no active odometer readings to void.")
      return active[-1]

    match = next((r for r in all_readings if r.reading_id == target_reading_id), None)
    if match is None:
      raise NotFoundError(
          f"Reading '{target_reading_id}' was not found on contract '{contract_id}'."
      )
    if match.status == "voided":
      raise ConflictError(f"Reading '{target_reading_id}' is already voided.")
    return match

  async def save_contract(
      self,
      user_id: str,
      payload: LeaseContractInput,
      *,
      idempotency_key: str | None = None,
  ) -> SavedContractResult:
    """Persist a confirmed lease contract."""
    contract = LeaseContract(
        contract_id=f"c_{uuid4().hex[:12]}",
        user_id=user_id,
        created_at=datetime.now(UTC),
        idempotency_key=idempotency_key,
        **payload.model_dump(),
    )
    saved, already_existed = await self._repo.create_contract(
        user_id, contract, idempotency_key=idempotency_key
    )
    total_days = max(1, (saved.end_date - saved.start_date).days)
    annual = saved.total_miles_allowed / (saved.duration_months / 12.0)
    return SavedContractResult(
        contract_id=saved.contract_id,
        annual_allowance=round(annual, 2),
        daily_budget_miles=round(saved.total_miles_allowed / total_days, 2),
        already_existed=already_existed,
    )

  async def preview_reading_anomalies(
      self,
      user_id: str,
      payload: OdometerEntryInput,
  ) -> list[str]:
    """Read current active ledger and return anomaly flags without writing."""
    contract = await self._repo.get_contract(user_id, payload.contract_id)
    if contract is None:
      raise NotFoundError(f"Contract '{payload.contract_id}' not found.")
    readings = await self._repo.list_readings(user_id, payload.contract_id)
    if any(
        r.reading_date == payload.reading_date and r.reading_miles == payload.reading_miles
        for r in readings
    ):
      return []
    flags, _, _, _ = detect_anomalies(
        contract=contract,
        active_readings=readings,
        reading_miles=payload.reading_miles,
        reading_date=payload.reading_date,
        today_date=self._today(),
    )
    return flags

  async def record_reading(
      self,
      user_id: str,
      payload: OdometerEntryInput,
      *,
      allow_anomaly: bool = False,
      idempotency_key: str | None = None,
  ) -> RecordedReadingResult:
    """Atomically verify anomalies, dedupe exact same-day check-ins, and insert a reading."""
    contract_check = await self._repo.get_contract(user_id, payload.contract_id)
    if contract_check is None:
      raise NotFoundError(f"Contract '{payload.contract_id}' not found.")
    existing = await self._repo.list_readings(user_id, payload.contract_id)
    dup = next(
        (
            r
            for r in existing
            if r.reading_date == payload.reading_date and r.reading_miles == payload.reading_miles
        ),
        None,
    )
    if dup is not None:
      return RecordedReadingResult(
          reading_id=dup.reading_id,
          delta_miles=dup.delta_miles,
          days_since_last=dup.days_since_last,
          miles_per_day=dup.miles_per_day,
          anomaly_flags=dup.anomaly_flags,
          already_existed=True,
      )

    today_snapshot = self._today()

    def _build(contract: LeaseContract, active: list[OdometerReading]) -> OdometerReading:
      flags, delta, days, pace = detect_anomalies(
          contract=contract,
          active_readings=active,
          reading_miles=payload.reading_miles,
          reading_date=payload.reading_date,
          today_date=today_snapshot,
      )
      if flags and not allow_anomaly:
        raise ValidationDomainError(
            f"Anomalous odometer reading requires confirmation: {', '.join(flags)}"
        )
      status: Literal["active", "anomalous"] = "anomalous" if flags else "active"
      return OdometerReading(
          reading_id=f"r_{uuid4().hex[:12]}",
          contract_id=contract.contract_id,
          user_id=user_id,
          reading_miles=payload.reading_miles,
          reading_date=payload.reading_date,
          delta_miles=delta,
          days_since_last=days,
          miles_per_day=pace,
          status=status,
          anomaly_flags=flags,
          note=payload.note,
          created_at=datetime.now(UTC),
          idempotency_key=idempotency_key,
      )

    saved, already_existed = await self._repo.record_reading_atomic(
        user_id, payload.contract_id, _build, idempotency_key=idempotency_key
    )
    return RecordedReadingResult(
        reading_id=saved.reading_id,
        delta_miles=saved.delta_miles,
        days_since_last=saved.days_since_last,
        miles_per_day=saved.miles_per_day,
        anomaly_flags=saved.anomaly_flags,
        already_existed=already_existed,
    )

  async def void_or_correct_reading(
      self,
      user_id: str,
      payload: VoidCorrectionInput,
      *,
      idempotency_key: str | None = None,
  ) -> VoidCorrectionResult:
    """Atomically void target_reading_id (or 'latest'), optionally log a replacement, and audit."""
    resolved_target = await self.resolve_target_reading(
        user_id, payload.contract_id, payload.target_reading_id
    )
    today_snapshot = self._today()

    def _build(
        contract: LeaseContract,
        active: list[OdometerReading],
        target: OdometerReading,
    ) -> tuple[OdometerReading, OdometerReading | None, AuditEvent]:
      now = datetime.now(UTC)
      remaining = [r for r in active if r.reading_id != target.reading_id]
      replacement: OdometerReading | None = None
      if payload.corrected_miles is not None:
        rep_date = payload.corrected_date or target.reading_date
        flags, delta, days, pace = detect_anomalies(
            contract=contract,
            active_readings=remaining,
            reading_miles=payload.corrected_miles,
            reading_date=rep_date,
            today_date=today_snapshot,
        )
        rep_status: Literal["active", "anomalous"] = "anomalous" if flags else "active"
        replacement = OdometerReading(
            reading_id=f"r_{uuid4().hex[:12]}",
            contract_id=contract.contract_id,
            user_id=user_id,
            reading_miles=payload.corrected_miles,
            reading_date=rep_date,
            delta_miles=delta,
            days_since_last=days,
            miles_per_day=pace,
            status=rep_status,
            anomaly_flags=flags,
            note=f"Correction for {target.reading_id}: {payload.reason}",
            created_at=now,
        )

      voided = target.model_copy(
          update={
              "status": "voided",
              "voided_reason": payload.reason,
              "superseded_by_reading_id": (
                  replacement.reading_id if replacement is not None else None
              ),
          }
      )
      audit = AuditEvent(
          event_id=f"a_{uuid4().hex[:12]}",
          contract_id=contract.contract_id,
          user_id=user_id,
          action="void_or_correct_odometer_reading",
          target_id=target.reading_id,
          reason=payload.reason,
          metadata={
              "original_miles": target.reading_miles,
              "replacement_reading_id": (
                  replacement.reading_id if replacement is not None else None
              ),
              "corrected_miles": payload.corrected_miles,
          },
          created_at=now,
      )
      return voided, replacement, audit

    voided, replacement, audit, already_existed = await self._repo.void_and_replace_atomic(
        user_id,
        payload.contract_id,
        resolved_target.reading_id,
        _build,
        idempotency_key=idempotency_key,
    )
    return VoidCorrectionResult(
        voided_reading_id=voided.reading_id,
        replacement_reading_id=(replacement.reading_id if replacement is not None else None),
        audit_event_id=audit.event_id,
        already_existed=already_existed,
    )

  async def add_planned_trip(
      self,
      user_id: str,
      payload: PlannedTripInput,
      *,
      idempotency_key: str | None = None,
      as_of_date: date | None = None,
  ) -> PlannedTripResult:
    """Record a user-confirmed future planned trip within the active lease term."""
    contract = await self._repo.get_contract(user_id, payload.contract_id)
    if contract is None:
      raise NotFoundError(f"Contract '{payload.contract_id}' not found.")
    effective_today = as_of_date or self._today()
    if payload.planned_date < effective_today:
      raise ValidationDomainError(
          f"planned_date ({payload.planned_date}) cannot be in the past before {effective_today}."
      )
    if payload.planned_date > contract.end_date:
      raise ValidationDomainError(
          f"planned_date ({payload.planned_date}) exceeds lease end_date ({contract.end_date})."
      )
    trip = PlannedTrip(
        trip_id=f"t_{uuid4().hex[:12]}",
        user_id=user_id,
        created_at=datetime.now(UTC),
        idempotency_key=idempotency_key,
        **payload.model_dump(),
    )
    saved, already_existed = await self._repo.add_planned_trip(
        user_id, payload.contract_id, trip, idempotency_key=idempotency_key
    )
    projection = await self.calculate_projection(
        user_id, payload.contract_id, as_of_date=as_of_date
    )
    return PlannedTripResult(
        trip_id=saved.trip_id,
        updated_projected_end_miles=projection.projected_end_miles,
        already_existed=already_existed,
    )

  async def calculate_projection(
      self,
      user_id: str,
      contract_id: str,
      *,
      as_of_date: date | None = None,
      user_timezone: str | None = None,
  ) -> MileageProjection:
    """Calculate deterministic mileage projection scoped to user_id."""
    contract, readings, trips = await asyncio.gather(
        self._repo.get_contract(user_id, contract_id),
        self._repo.list_readings(user_id, contract_id),
        self._repo.list_planned_trips(user_id, contract_id),
    )
    if contract is None:
      raise NotFoundError(f"Contract '{contract_id}' not found.")
    effective_date = as_of_date or (
        today_for_tz(user_timezone) if user_timezone else self._today()
    )
    return compute_projection_from_state(
        contract=contract,
        readings=readings,
        planned_trips=trips,
        as_of_date=effective_date,
    )

  async def simulate_trip_overage_impact(
      self,
      user_id: str,
      *,
      contract_id: str,
      trip_miles: int,
      rental_estimate_usd: float = 0.0,
      second_car_mpg_delta_usd: float = 0.0,
      as_of_date: date | None = None,
  ) -> TripImpactComparison:
    """Compare incremental lease overage cost vs. rental and secondary vehicle."""
    if trip_miles <= 0:
      raise ValidationDomainError("trip_miles must be greater than 0.")
    if rental_estimate_usd < 0 or second_car_mpg_delta_usd < 0:
      raise ValidationDomainError("Cost estimates cannot be negative.")

    contract = await self._repo.get_contract(user_id, contract_id)
    if contract is None:
      raise NotFoundError(f"Contract '{contract_id}' not found.")
    projection = await self.calculate_projection(user_id, contract_id, as_of_date=as_of_date)

    new_overage = max(
        0.0, (projection.projected_end_miles + trip_miles) - contract.total_miles_allowed
    )
    new_cost = new_overage * contract.excess_mile_rate_usd
    incremental_lease_cost = round(max(0.0, new_cost - projection.estimated_overage_cost_usd), 2)
    rental_net_delta = round(rental_estimate_usd - incremental_lease_cost, 2)

    candidates: dict[Literal["leased_vehicle", "rental_vehicle", "second_vehicle"], float] = {
        "leased_vehicle": incremental_lease_cost,
    }
    if rental_estimate_usd > 0:
      candidates["rental_vehicle"] = rental_estimate_usd
    if second_car_mpg_delta_usd > 0:
      candidates["second_vehicle"] = second_car_mpg_delta_usd
    recommended = min(candidates, key=lambda k: candidates[k])

    rate = contract.excess_mile_rate_usd
    if rental_estimate_usd > 0 and rate > 0:
      free_cushion = max(0.0, contract.total_miles_allowed - projection.projected_end_miles)
      breakeven = round(free_cushion + (rental_estimate_usd / rate), 2)
    else:
      breakeven = 0.0

    return TripImpactComparison(
        contract_id=contract_id,
        trip_miles=trip_miles,
        incremental_lease_cost_usd=incremental_lease_cost,
        rental_estimate_usd=round(rental_estimate_usd, 2),
        rental_net_delta_usd=rental_net_delta,
        second_car_mpg_delta_usd=round(second_car_mpg_delta_usd, 2),
        recommended_vehicle=recommended,
        breakeven_miles=breakeven,
    )

  async def compare_end_of_lease_options(
      self,
      user_id: str,
      *,
      contract_id: str,
      estimated_market_value_usd: float,
      early_mile_bundle_rate_usd: float,
      sales_tax_rate_pct: float = 0.0,
      third_party_buyout_allowed: bool = True,
      as_of_date: date | None = None,
  ) -> LeaseOptionsMatrix:
    """Compute informational 4-path lease-end financial comparison."""
    if (
        estimated_market_value_usd < 0
        or early_mile_bundle_rate_usd < 0
        or sales_tax_rate_pct < 0
    ):
      raise ValidationDomainError("Rates and valuations cannot be negative.")

    contract = await self._repo.get_contract(user_id, contract_id)
    if contract is None:
      raise NotFoundError(f"Contract '{contract_id}' not found.")
    projection = await self.calculate_projection(user_id, contract_id, as_of_date=as_of_date)

    turn_in_cost = projection.estimated_overage_cost_usd + contract.disposition_fee_usd
    prebuy_cost = (
        projection.projected_overage_miles * early_mile_bundle_rate_usd
    ) + contract.disposition_fee_usd
    buyout_total = (
        contract.residual_value_usd * (1.0 + (sales_tax_rate_pct / 100.0))
        + contract.purchase_option_fee_usd
    )
    buyout_equity = estimated_market_value_usd - buyout_total

    warnings: list[str] = [
        "Pre-purchased mileage bundles are typically non-refundable if unused at turn-in."
    ]
    if not third_party_buyout_allowed:
      warnings.append(
          "Lessor restricts third-party buyouts: capturing equity requires self-buyout and title transfer before resale."
      )

    if buyout_equity > 0:
      rec = f"Lease buyout yields estimated +${buyout_equity:,.2f} equity and avoids turn-in fees/penalties."
    elif prebuy_cost < turn_in_cost:
      rec = f"Pre-buying discounted miles saves ~${(turn_in_cost - prebuy_cost):,.2f} vs. standard turn-in penalty."
    else:
      rec = f"Standard lease turn-in (${turn_in_cost:,.2f}) is lower cost than pre-buying miles."

    return LeaseOptionsMatrix(
        contract_id=contract_id,
        projected_overage_miles=projection.projected_overage_miles,
        turn_in_cost_usd=round(turn_in_cost, 2),
        prebuy_cost_usd=round(prebuy_cost, 2),
        buyout_total_cost_usd=round(buyout_total, 2),
        buyout_net_equity_usd=round(buyout_equity, 2),
        third_party_buyout_allowed=third_party_buyout_allowed,
        recommendation=rec,
        warnings=warnings,
        estimate_disclaimer=(
            "Informational estimate only. Actual tax, registration, wear-and-tear, and "
            "payoff amounts depend on your lessor statement and jurisdiction."
        ),
    )

  async def generate_draft_action(
      self,
      user_id: str,
      *,
      action_type: Literal["ics_reminder", "lessor_prebuy_email"],
      contract_id: str,
      summary: str,
  ) -> DraftActionArtifact:
    """Create a manual-send .ics reminder or lessor pre-buy email draft."""
    contract = await self._repo.get_contract(user_id, contract_id)
    if contract is None:
      raise NotFoundError(f"Contract '{contract_id}' not found.")

    if action_type == "ics_reminder":
      next_due = self._today() + timedelta(days=30)
      dt_str = next_due.strftime("%Y%m%d")
      uid = f"milewise-{contract.contract_id}-{dt_str}.milewise.local"
      artifact_text = "\r\n".join(
          [
              "BEGIN:VCALENDAR",
              "VERSION:2.0",
              "PRODID:-//MileWise//Lease Mileage Concierge//EN",
              "BEGIN:VEVENT",
              f"UID:{uid}",
              f"DTSTART;VALUE=DATE:{dt_str}",
              f"SUMMARY:MileWise Odometer Check-In ({contract.vehicle_name})",
              f"DESCRIPTION:{summary}",
              "END:VEVENT",
              "END:VCALENDAR",
          ]
      )
    else:
      artifact_text = (
          f"Subject: Mileage Package / Buyout Options Inquiry - {contract.vehicle_name}\n\n"
          f"Hello Lessor Customer Care,\n\n"
          f"I would like to review discounted mid-lease mileage bundle pricing and current "
          f"purchase payoff details for my {contract.vehicle_name} lease (term ending "
          f"{contract.end_date.isoformat()}).\n\nContext: {summary}\n\n"
          f"Thank you,\n[Please enter your name & contract reference]"
      )

    return DraftActionArtifact(
        action_type=action_type,
        contract_id=contract_id,
        artifact_text=artifact_text,
        requires_manual_send=True,
    )
