"""Shared LedgerRepository contract suite (SQLite always; Firestore when emulator active)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import pytest

from app.models.schemas import (
    ConflictError,
    LeaseContractInput,
    NotFoundError,
    OdometerEntryInput,
    PlannedTripInput,
    VoidCorrectionInput,
)
from app.storage.firestore_repo import FirestoreLedgerRepository
from app.storage.repository import LedgerRepository
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "firestore",
            marks=pytest.mark.skipif(
                not os.getenv("FIRESTORE_EMULATOR_HOST"),
                reason="Set FIRESTORE_EMULATOR_HOST to run Firestore contract suite",
            ),
        ),
    ]
)
async def contract_repo(request: pytest.FixtureRequest, tmp_path) -> AsyncIterator[LedgerRepository]:
  """Yield initialized LedgerRepository backend under test."""
  if request.param == "sqlite":
    repo = SqliteLedgerRepository(tmp_path / "repo_contract.db")
    await repo.init()
    try:
      yield repo
    finally:
      await repo.close()
    return

  fs_repo = FirestoreLedgerRepository(
      project=os.environ.get("GOOGLE_CLOUD_PROJECT", "milewise-emulator"),
      database=os.environ.get("FIRESTORE_DATABASE", "(default)"),
  )
  await fs_repo.init()
  yield fs_repo


async def test_repository_contract_crud_idempotency_isolation_and_audit(
    contract_repo: LedgerRepository,
) -> None:
  """All LedgerRepository implementations must satisfy identical persistence invariants."""
  svc = LedgerService(contract_repo)
  tag = datetime.now(UTC).strftime("%H%M%S%f")
  owner = f"owner_{tag}"
  other = f"other_{tag}"

  created = await svc.save_contract(
      owner,
      LeaseContractInput(
          vehicle_name="2026 Contract Parity",
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
          start_odometer=25,
      ),
      idempotency_key=f"c_idem_{tag}",
  )
  replay_c = await svc.save_contract(
      owner,
      LeaseContractInput(
          vehicle_name="2026 Contract Parity",
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
          start_odometer=25,
      ),
      idempotency_key=f"c_idem_{tag}",
  )
  assert replay_c.already_existed is True
  assert replay_c.contract_id == created.contract_id

  # Cross-user reads return None / NotFoundError
  assert await contract_repo.get_contract(other, created.contract_id) is None
  with pytest.raises(NotFoundError):
    await svc.calculate_projection(other, created.contract_id, as_of_date=date(2026, 6, 1))

  # Atomic recording + anomaly replay
  r1 = await svc.record_reading(
      owner,
      OdometerEntryInput(
          contract_id=created.contract_id,
          reading_miles=3_025,
          reading_date=date(2026, 4, 1),
          note="Q1 checkpoint",
      ),
      idempotency_key=f"r_idem_{tag}",
  )
  assert r1.delta_miles == 3_000

  void_res = await svc.void_or_correct_reading(
      owner,
      VoidCorrectionInput(
          contract_id=created.contract_id,
          target_reading_id=r1.reading_id,
          reason="Adjusted Q1 reading",
          corrected_miles=2_925,
          corrected_date=date(2026, 4, 1),
      ),
      idempotency_key=f"v_idem_{tag}",
  )
  assert void_res.replacement_reading_id is not None

  with pytest.raises(ConflictError):
    await svc.void_or_correct_reading(
        owner,
        VoidCorrectionInput(
            contract_id=created.contract_id,
            target_reading_id=r1.reading_id,
            reason="Duplicate void",
        ),
        idempotency_key=f"v_idem_dup_{tag}",
    )

  trip = await svc.add_planned_trip(
      owner,
      PlannedTripInput(
          contract_id=created.contract_id,
          title="Holiday Run",
          trip_miles=400,
          planned_date=date(2026, 12, 20),
      ),
      idempotency_key=f"t_idem_{tag}",
      as_of_date=date(2026, 4, 1),
  )
  assert trip.updated_projected_end_miles > 2_900

  audits = await contract_repo.list_audit_events(owner, created.contract_id)
  assert len(audits) == 1
  assert audits[0].target_id == r1.reading_id
