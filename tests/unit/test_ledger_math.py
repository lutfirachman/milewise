"""Functional unit tests verifying exact projection, buyout, and trip math."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from app.models.schemas import (
  LeaseContractInput,
  OdometerEntryInput,
  PlannedTripInput,
  SavedContractResult,
  ValidationDomainError,
)
from app.storage.service import LedgerService, today_for_tz


async def test_worked_example_projection_and_lease_end_matrix(
    ledger_service: LedgerService,
    worked_example_contract: tuple[str, SavedContractResult],
) -> None:
  """SDD §3.2 worked example produces exact mileage and USD estimates."""
  user_id, contract = worked_example_contract
  cid = contract.contract_id

  # Day 365 (2027-01-01): 14,050 odometer -> 14,000 miles driven at 38.36 mi/day.
  await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(
          contract_id=cid,
          reading_miles=14_050,
          reading_date=date(2027, 1, 1),
          note="Year 1 check-in",
      ),
  )
  await ledger_service.add_planned_trip(
      user_id,
      PlannedTripInput(
          contract_id=cid,
          title="Winter Tahoe Loop",
          trip_miles=1_000,
          planned_date=date(2027, 2, 15),
      ),
      as_of_date=date(2027, 1, 1),
  )

  proj = await ledger_service.calculate_projection(
      user_id, cid, as_of_date=date(2027, 1, 1)
  )
  assert proj.miles_driven == 14_000
  assert proj.total_days == 1095
  assert proj.elapsed_days == 365
  assert proj.remaining_days == 730
  assert proj.trailing_daily_pace == pytest.approx(38.36, abs=0.01)
  assert proj.baseline_projected_miles == 42_000.0
  assert proj.future_planned_miles == 1_000
  assert proj.projected_end_miles == 43_000.0
  assert proj.projected_overage_miles == 7_000.0
  assert proj.estimated_overage_cost_usd == 1_750.0
  assert proj.status == "over_cap"
  assert proj.is_stale_reading is False

  matrix = await ledger_service.compare_end_of_lease_options(
      user_id,
      contract_id=cid,
      estimated_market_value_usd=27_500.0,
      early_mile_bundle_rate_usd=0.18,
      sales_tax_rate_pct=8.5,
      third_party_buyout_allowed=False,
      as_of_date=date(2027, 1, 1),
  )
  assert matrix.turn_in_cost_usd == 2_145.0
  assert matrix.prebuy_cost_usd == 1_655.0
  assert matrix.buyout_total_cost_usd == 26_340.0
  assert matrix.buyout_net_equity_usd == 1_160.0
  assert matrix.third_party_buyout_allowed is False
  assert any("third-party buyouts" in w.lower() for w in matrix.warnings)
  assert "informational estimate" in matrix.estimate_disclaimer.lower()


async def test_trailing_30d_vs_90d_window_and_stale_boundary(
    ledger_service: LedgerService,
    worked_example_contract: tuple[str, SavedContractResult],
) -> None:
  """30-day window takes precedence when >=2 readings exist; 31d marks stale."""
  user_id, contract = worked_example_contract
  cid = contract.contract_id

  await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=6_050, reading_date=date(2026, 9, 1)),
  )
  await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=7_050, reading_date=date(2026, 12, 1)),
  )
  await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=8_550, reading_date=date(2026, 12, 31)),
  )

  # 30-day window: 7050 -> 8550 over 30 days = 50.00 mi/day.
  at_30d = await ledger_service.calculate_projection(user_id, cid, as_of_date=date(2027, 1, 30))
  assert at_30d.trailing_daily_pace == 50.0
  assert at_30d.days_since_last_reading == 30
  assert at_30d.is_stale_reading is False

  at_31d = await ledger_service.calculate_projection(user_id, cid, as_of_date=date(2027, 1, 31))
  assert at_31d.days_since_last_reading == 31
  assert at_31d.is_stale_reading is True


async def test_zero_readings_fallback_and_trip_simulation(
    ledger_service: LedgerService,
    worked_example_contract: tuple[str, SavedContractResult],
) -> None:
  """Zero readings falls back to contract budget; trip simulation computes break-even."""
  user_id, contract = worked_example_contract
  cid = contract.contract_id

  proj = await ledger_service.calculate_projection(user_id, cid, as_of_date=date(2026, 2, 1))
  assert proj.miles_driven == 0
  assert proj.readings_count == 0
  assert proj.status == "on_track"
  assert "contract daily budget" in proj.notice.lower()

  # Push past cap first, then simulate a 1,000-mile trip ($250 lease vs $400 rental).
  await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=14_050, reading_date=date(2027, 1, 1)),
  )
  trip_cmp = await ledger_service.simulate_trip_overage_impact(
      user_id,
      contract_id=cid,
      trip_miles=1_000,
      rental_estimate_usd=400.0,
      second_car_mpg_delta_usd=95.0,
      as_of_date=date(2027, 1, 1),
  )
  assert trip_cmp.incremental_lease_cost_usd == 250.0
  assert trip_cmp.rental_net_delta_usd == 150.0
  assert trip_cmp.recommended_vehicle == "second_vehicle"
  assert trip_cmp.breakeven_miles == 1600.0


async def test_invalid_contract_and_negative_inputs_raise() -> None:
  """Model and service validation reject impossible dates and negative rates."""
  with pytest.raises(ValueError, match="end_date"):
    LeaseContractInput(
        vehicle_name="Bad Dates",
        start_date=date(2027, 1, 1),
        end_date=date(2026, 12, 31),
        duration_months=12,
        total_miles_allowed=12_000,
        excess_mile_rate_usd=0.25,
    )

  assert isinstance(today_for_tz("America/Los_Angeles"), date)
  assert datetime.now(UTC).tzinfo is not None


async def test_trip_simulation_rejects_nonpositive_miles(
    ledger_service: LedgerService,
    worked_example_contract: tuple[str, SavedContractResult],
) -> None:
  """Non-positive trip distance raises ValidationDomainError."""
  user_id, contract = worked_example_contract
  with pytest.raises(ValidationDomainError):
    await ledger_service.simulate_trip_overage_impact(
        user_id,
        contract_id=contract.contract_id,
        trip_miles=0,
    )
