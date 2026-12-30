"""Shared async fixtures for MileWise test suites."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path

import pytest

from app.models.schemas import LeaseContractInput, SavedContractResult
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
async def sqlite_repo(tmp_path: Path) -> AsyncIterator[SqliteLedgerRepository]:
  """Provide a freshly initialized per-test SQLite LedgerRepository."""
  repo = SqliteLedgerRepository(tmp_path / "milewise_test.db")
  await repo.init()
  try:
    yield repo
  finally:
    await repo.close()


@pytest.fixture
def ledger_service(sqlite_repo: SqliteLedgerRepository) -> LedgerService:
  """Provide a LedgerService bound to an isolated SQLite repository with fixed worked-example date."""
  return LedgerService(
      sqlite_repo,
      default_timezone="America/Los_Angeles",
      today_provider=lambda: date(2027, 2, 1),
  )


@pytest.fixture
async def worked_example_contract(
    ledger_service: LedgerService,
) -> tuple[str, SavedContractResult]:
  """Create the 36-month Civic Touring worked-example contract for user_a."""
  user_id = "user_a"
  saved = await ledger_service.save_contract(
      user_id,
      LeaseContractInput(
          vehicle_name="2026 Civic Touring",
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
          start_odometer=50,
          residual_value_usd=24_000.0,
          disposition_fee_usd=395.0,
          purchase_option_fee_usd=300.0,
      ),
  )
  return user_id, saved


@pytest.fixture
def synthetic_pdf_bytes() -> bytes:
  """Read raw bytes of the synthetic sample lease agreement PDF."""
  return (PROJECT_ROOT / "samples" / "synthetic_lease_contract.pdf").read_bytes()
