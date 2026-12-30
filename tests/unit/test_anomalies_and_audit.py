"""Unit tests for anomaly detection, void/correction audit trail, and idempotency."""

from __future__ import annotations

from datetime import date

import pytest

from app.models.schemas import (
    ConflictError,
    OdometerEntryInput,
    SavedContractResult,
    ValidationDomainError,
    VoidCorrectionInput,
)
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository


async def test_all_four_anomaly_signals_trigger_and_normal_read_passes(
    ledger_service: LedgerService,
    worked_example_contract: tuple[str, SavedContractResult],
) -> None:
  """Verify backwards, >300 mi/day spike, 3x pace outlier, and digit transposition."""
  user_id, contract = worked_example_contract
  cid = contract.contract_id

  # Normal history (~33 mi/day across 3 checkpoints)
  await ledger_service.record_reading(
      user_id, OdometerEntryInput(contract_id=cid, reading_miles=1_050, reading_date=date(2026, 2, 1))
  )
  await ledger_service.record_reading(
      user_id, OdometerEntryInput(contract_id=cid, reading_miles=2_050, reading_date=date(2026, 3, 3))
  )
  await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=14_050, reading_date=date(2027, 1, 1)),
  )

  # Negative control: normal ~40 mi/day check-in raises 0 flags
  normal_flags = await ledger_service.preview_reading_anomalies(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=14_850, reading_date=date(2027, 1, 21)),
  )
  assert normal_flags == []

  # 1. Backwards reading
  back_flags = await ledger_service.preview_reading_anomalies(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=13_900, reading_date=date(2027, 1, 5)),
  )
  assert "backwards_reading" in back_flags

  # 2. Adjacent digit transposition + daily spike (14,050 -> 14,820 typed as 18,420)
  await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=14_820, reading_date=date(2027, 1, 20)),
  )
  trans_flags = await ledger_service.preview_reading_anomalies(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=18_420, reading_date=date(2027, 1, 21)),
  )
  assert "daily_spike" in trans_flags
  assert "adjacent_digit_transposition" in trans_flags
  assert "pace_outlier_3x" in trans_flags

  # 3. Direct >3x pace outlier without hitting 300 mi/day (~180 mi/day vs ~38 mi/day trailing)
  pace_flags = await ledger_service.preview_reading_anomalies(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=15_540, reading_date=date(2027, 1, 24)),
  )
  assert pace_flags == ["pace_outlier_3x"]

  # Attempting to write an anomalous entry without allow_anomaly must fail closed
  with pytest.raises(ValidationDomainError, match="requires confirmation"):
    await ledger_service.record_reading(
        user_id,
        OdometerEntryInput(contract_id=cid, reading_miles=18_420, reading_date=date(2027, 1, 21)),
    )


async def test_void_and_replace_updates_audit_log_and_projection(
    ledger_service: LedgerService,
    sqlite_repo: SqliteLedgerRepository,
    worked_example_contract: tuple[str, SavedContractResult],
) -> None:
  """Voiding a bad reading preserves immutable audit history and fixes projection."""
  user_id, contract = worked_example_contract
  cid = contract.contract_id

  bad = await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=18_420, reading_date=date(2027, 1, 1)),
      allow_anomaly=True,
      idempotency_key="fc-bad-1",
  )
  # Replay with same idempotency_key returns existing entry cleanly
  replay = await ledger_service.record_reading(
      user_id,
      OdometerEntryInput(contract_id=cid, reading_miles=18_420, reading_date=date(2027, 1, 1)),
      allow_anomaly=True,
      idempotency_key="fc-bad-1",
  )
  assert replay.already_existed is True
  assert replay.reading_id == bad.reading_id

  void_res = await ledger_service.void_or_correct_reading(
      user_id,
      VoidCorrectionInput(
          contract_id=cid,
          target_reading_id=bad.reading_id,
          reason="Transposed 14,050 as 18,420",
          corrected_miles=14_050,
          corrected_date=date(2027, 1, 1),
      ),
      idempotency_key="fc-void-1",
  )
  assert void_res.voided_reading_id == bad.reading_id
  assert void_res.replacement_reading_id is not None

  # Re-voiding an already voided row raises ConflictError (without idempotency replay)
  with pytest.raises(ConflictError):
    await ledger_service.void_or_correct_reading(
        user_id,
        VoidCorrectionInput(
            contract_id=cid,
            target_reading_id=bad.reading_id,
            reason="Double void attempt",
        ),
        idempotency_key="fc-void-2",
    )

  # Verify projection now uses replacement 14,050 -> 42,000 mi baseline (exact!)
  proj = await ledger_service.calculate_projection(user_id, cid, as_of_date=date(2027, 1, 1))
  assert proj.baseline_projected_miles == 42_000.0
  assert proj.readings_count == 1

  audits = await sqlite_repo.list_audit_events(user_id, cid)
  assert len(audits) == 1
  assert audits[0].target_id == bad.reading_id
  assert audits[0].metadata["corrected_miles"] == 14_050
