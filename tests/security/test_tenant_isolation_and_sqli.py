"""Security tests for strict per-user tenant isolation (IDOR) and SQL injection."""

from __future__ import annotations

from datetime import date

import pytest

from app.models.schemas import (
    LeaseContractInput,
    NotFoundError,
    OdometerEntryInput,
    PlannedTripInput,
    SavedContractResult,
    VoidCorrectionInput,
)
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository


async def test_cross_tenant_idor_access_is_denied(
    ledger_service: LedgerService,
    sqlite_repo: SqliteLedgerRepository,
    worked_example_contract: tuple[str, SavedContractResult],
) -> None:
  """user_b cannot read, mutate, void, trip-plan, or project user_a's contract."""
  owner, contract = worked_example_contract
  cid = contract.contract_id
  attacker = "user_b"

  rec = await ledger_service.record_reading(
      owner,
      OdometerEntryInput(contract_id=cid, reading_miles=5_000, reading_date=date(2026, 6, 1)),
  )

  # Direct repository isolation
  assert await sqlite_repo.get_contract(attacker, cid) is None
  assert await sqlite_repo.list_contracts(attacker) == []
  assert await sqlite_repo.list_readings(attacker, cid, include_voided=True) == []

  # Service operations fail with NotFoundError (do not leak existence across tenants)
  with pytest.raises(NotFoundError):
    await ledger_service.calculate_projection(attacker, cid, as_of_date=date(2026, 6, 1))

  with pytest.raises(NotFoundError):
    await ledger_service.record_reading(
        attacker,
        OdometerEntryInput(contract_id=cid, reading_miles=5_200, reading_date=date(2026, 6, 2)),
    )

  with pytest.raises(NotFoundError):
    await ledger_service.void_or_correct_reading(
        attacker,
        VoidCorrectionInput(contract_id=cid, target_reading_id=rec.reading_id, reason="IDOR"),
    )

  with pytest.raises(NotFoundError):
    await ledger_service.add_planned_trip(
        attacker,
        PlannedTripInput(
            contract_id=cid,
            title="Unauthorized trip",
            trip_miles=100,
            planned_date=date(2026, 7, 1),
        ),
    )


async def test_sql_injection_payloads_stay_parameterized(
    ledger_service: LedgerService,
    sqlite_repo: SqliteLedgerRepository,
) -> None:
  """SQLi strings in vehicle_name/notes are stored literally without schema tampering."""
  sqli_payload = "Civic'; DROP TABLE contracts; --"
  saved = await ledger_service.save_contract(
      "user_sqli",
      LeaseContractInput(
          vehicle_name=sqli_payload,
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
      ),
  )
  await ledger_service.record_reading(
      "user_sqli",
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=1_200,
          reading_date=date(2026, 2, 1),
          note="\" OR 1=1 --",
      ),
  )
  fetched = await sqlite_repo.get_contract("user_sqli", saved.contract_id)
  assert fetched is not None
  assert fetched.vehicle_name == sqli_payload
  assert await sqlite_repo.list_contracts("other_user") == []
