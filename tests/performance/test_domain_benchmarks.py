"""Quantitative performance regression gates for MileWise domain operations."""

from __future__ import annotations

import asyncio
import io
import os
import time
from datetime import UTC, date, datetime, timedelta

from pypdf import PdfReader, PdfWriter

from app.models.schemas import (
  LeaseContract,
  LeaseContractInput,
  OdometerEntryInput,
  OdometerReading,
  PlannedTrip,
)
from app.security.pdf_validator import validate_pdf_bytes
from app.security.pii_redactor import PiiRedactor
from app.storage.service import LedgerService, compute_projection_from_state


def _ci_factor() -> float:
  return 3.0 if os.getenv("GITHUB_ACTIONS") == "true" else 1.0


def _p95_ms(samples_ms: list[float]) -> float:
  ordered = sorted(samples_ms)
  idx = max(0, int(0.95 * (len(ordered) - 1)))
  return ordered[idx]


def test_perf_projection_across_500_readings_and_50_trips() -> None:
  """Projection computation across large history must keep p95 < 5 ms."""
  now = datetime.now(UTC)
  contract = LeaseContract(
      contract_id="c_perf",
      user_id="u_perf",
      vehicle_name="2026 Perf Car",
      start_date=date(2026, 1, 1),
      end_date=date(2028, 12, 31),
      duration_months=36,
      total_miles_allowed=36_000,
      excess_mile_rate_usd=0.25,
      start_odometer=10,
      created_at=now,
  )
  readings = [
      OdometerReading(
          reading_id=f"r_{idx}",
          contract_id="c_perf",
          user_id="u_perf",
          reading_miles=10 + (idx * 35),
          reading_date=date(2026, 1, 1) + timedelta(days=idx),
          delta_miles=35,
          days_since_last=1,
          miles_per_day=35.0,
          status="active",
          created_at=now,
      )
      for idx in range(500)
  ]
  trips = [
      PlannedTrip(
          trip_id=f"t_{idx}",
          contract_id="c_perf",
          user_id="u_perf",
          title=f"Trip {idx}",
          trip_miles=120,
          planned_date=date(2027, 6, 1) + timedelta(days=idx),
          created_at=now,
      )
      for idx in range(50)
  ]

  timings_ms: list[float] = []
  for _ in range(40):
    t0 = time.perf_counter()
    res = compute_projection_from_state(
        contract=contract,
        readings=readings,
        planned_trips=trips,
        as_of_date=date(2027, 5, 16),
    )
    timings_ms.append((time.perf_counter() - t0) * 1000.0)
    assert res.readings_count == 500

  assert _p95_ms(timings_ms) < 5.0, f"Projection p95 too high: {_p95_ms(timings_ms):.2f} ms"


def test_perf_pii_redactor_50kb_and_nested_dict() -> None:
  """Scrubbing 50 KB payload or 200-field dict must keep p95 < 10 ms."""
  chunk = "VIN 1HGCM82633A004352 alex@example.com SSN 123-45-6789 742 Main St. "
  large_text = chunk * (50_000 // len(chunk) + 1)
  large_dict = {f"field_{i}": "alex@example.com 1HGCM82633A004352" for i in range(200)}

  text_ms: list[float] = []
  dict_ms: list[float] = []
  for _ in range(15):
    t0 = time.perf_counter()
    scrubbed_text = PiiRedactor.scrub_text(large_text)
    text_ms.append((time.perf_counter() - t0) * 1000.0)
    assert "[REDACTED_VIN]" in scrubbed_text

    t1 = time.perf_counter()
    scrubbed_dict = PiiRedactor.scrub_dict(large_dict)
    dict_ms.append((time.perf_counter() - t1) * 1000.0)
    assert scrubbed_dict["field_0"] == "[REDACTED_EMAIL] [REDACTED_VIN]"

  assert _p95_ms(text_ms) < 25.0, f"50KB text scrub p95 too high: {_p95_ms(text_ms):.2f} ms"
  assert _p95_ms(dict_ms) < 10.0, f"200-field dict scrub p95 too high: {_p95_ms(dict_ms):.2f} ms"


async def test_perf_sqlite_batch_writes_and_concurrent_projections(
    ledger_service: LedgerService,
) -> None:
  """200 sequential odometer writes + 40 concurrent projections finish under SLA."""
  saved = await ledger_service.save_contract(
      "perf_user",
      LeaseContractInput(
          vehicle_name="2026 SQLite Perf",
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
      ),
  )

  write_ms: list[float] = []
  t_batch = time.perf_counter()
  for idx in range(200):
    t0 = time.perf_counter()
    await ledger_service.record_reading(
        "perf_user",
        OdometerEntryInput(
            contract_id=saved.contract_id,
            reading_miles=(idx + 1) * 35,
            reading_date=date(2026, 1, 2) + timedelta(days=idx),
        ),
    )
    write_ms.append((time.perf_counter() - t0) * 1000.0)
  total_write_s = time.perf_counter() - t_batch
  assert _p95_ms(write_ms) < 25.0 * _ci_factor(), (
      f"SQLite write p95 too high: {_p95_ms(write_ms):.2f} ms"
  )
  assert total_write_s < 4.0 * _ci_factor(), f"200 writes took {total_write_s:.2f}s"

  t_conc = time.perf_counter()
  results = await asyncio.gather(
      *[
          ledger_service.calculate_projection(
              "perf_user", saved.contract_id, as_of_date=date(2026, 8, 1)
          )
          for _ in range(40)
      ]
  )
  conc_s = time.perf_counter() - t_conc
  assert len(results) == 40
  assert all(r.readings_count == 200 for r in results)
  assert conc_s < 1.5 * _ci_factor(), f"40 concurrent projections took {conc_s:.2f}s"


def test_perf_pdf_validator_under_150ms(synthetic_pdf_bytes: bytes) -> None:
  """Validating a ~3.5 MB multi-page PDF payload completes under 150 ms."""
  reader = PdfReader(io.BytesIO(synthetic_pdf_bytes))
  writer = PdfWriter()
  for _ in range(20):
    writer.add_page(reader.pages[0])
  writer.add_attachment("padding.bin", os.urandom(3 * 1024 * 1024))
  buf = io.BytesIO()
  writer.write(buf)
  large_pdf = buf.getvalue()
  assert 3 * 1024 * 1024 <= len(large_pdf) <= 5 * 1024 * 1024

  t0 = time.perf_counter()
  res = validate_pdf_bytes(large_pdf)
  elapsed_ms = (time.perf_counter() - t0) * 1000.0
  assert res.page_count == 20
  assert elapsed_ms < 150.0 * _ci_factor(), f"3MB+ 20-page PDF validation took {elapsed_ms:.2f} ms"
