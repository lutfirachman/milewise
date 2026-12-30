"""HTTP endpoint latency and concurrency benchmarks for MileWise dashboard."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

from app.config import Settings
from app.models.schemas import LeaseContractInput, OdometerEntryInput, PlannedTripInput
from app.security.auth import SESSION_COOKIE_NAME, AuthenticatedUser, sign_session_cookie
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository
from dashboard.main import create_app


async def test_perf_health_and_dashboard_http_latencies(tmp_path: Path) -> None:
  """Verify /health p95 < 5 ms and populated /api/dashboard p95 < 30 ms plus concurrency."""
  settings = Settings(
      _env_file=None,
      app_env="test",
      auth_mode="dev_local",
      public_base_url="http://testserver",
      sqlite_db_path=str(tmp_path / "http_perf.db"),
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'http_perf_sess.db'}",
  )
  repo = SqliteLedgerRepository(settings.sqlite_db_path)
  svc = LedgerService(repo)
  user_id = "dev_perf"
  saved = await svc.save_contract(
      user_id,
      LeaseContractInput(
          vehicle_name="2026 Perf Sedan",
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
          start_odometer=50,
      ),
  )
  for idx in range(25):
    await svc.record_reading(
        user_id,
        OdometerEntryInput(
            contract_id=saved.contract_id,
            reading_miles=50 + (idx + 1) * 400,
            reading_date=date(2026, 1, 1) + timedelta(days=(idx + 1) * 12),
            note=f"Checkpoint {idx}",
        ),
    )
  for idx in range(5):
    await svc.add_planned_trip(
        user_id,
        PlannedTripInput(
            contract_id=saved.contract_id,
            title=f"Trip {idx}",
            trip_miles=250,
            planned_date=date(2027, 6, 1) + timedelta(days=idx * 10),
        ),
    )

  app = create_app(settings, ledger_repo=repo)
  cookie = sign_session_cookie(
      AuthenticatedUser(
          user_id=user_id,
          email="perf@example.com",
          name="Perf Driver",
          auth_mode="dev_local",
      ),
      settings,
  )

  try:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
      client.cookies.set(SESSION_COOKIE_NAME, cookie)

      health_ms: list[float] = []
      for _ in range(50):
        t0 = time.perf_counter()
        res = await client.get("/health")
        health_ms.append((time.perf_counter() - t0) * 1000.0)
        assert res.status_code == 200

      dash_ms: list[float] = []
      for _ in range(30):
        t0 = time.perf_counter()
        res = await client.get(f"/api/dashboard?contract_id={saved.contract_id}")
        dash_ms.append((time.perf_counter() - t0) * 1000.0)
        assert res.status_code == 200

      t_par = time.perf_counter()
      concurrent = await asyncio.gather(
          *[client.get(f"/api/dashboard?contract_id={saved.contract_id}") for _ in range(20)]
      )
      par_elapsed_ms = (time.perf_counter() - t_par) * 1000.0
      assert all(r.status_code == 200 for r in concurrent)

      _ci_factor = 3.0 if os.getenv("GITHUB_ACTIONS") == "true" else 1.0
      health_p95 = sorted(health_ms[2:])[int(0.95 * (len(health_ms) - 3))]
      dash_p95 = sorted(dash_ms[2:])[int(0.95 * (len(dash_ms) - 3))]
      assert health_p95 < 5.0 * _ci_factor, f"/health p95 too slow: {health_p95:.2f} ms"
      assert dash_p95 < 30.0 * _ci_factor, f"/api/dashboard p95 too slow: {dash_p95:.2f} ms"
      assert par_elapsed_ms < 500.0 * _ci_factor, (
          f"20 concurrent /api/dashboard too slow: {par_elapsed_ms:.2f} ms"
      )
  finally:
    await repo.close()
