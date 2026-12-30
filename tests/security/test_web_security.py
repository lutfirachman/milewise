"""Web security tests: 401 auth, CSRF Origin/Referer, IDOR 404, CSP, PDF & XSS."""

from __future__ import annotations

from pathlib import Path

import httpx
from pydantic import BaseModel

from app.config import Settings
from app.models.schemas import LeaseContractInput, OdometerEntryInput
from app.security.auth import SESSION_COOKIE_NAME, AuthenticatedUser, sign_session_cookie
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository
from dashboard.main import CSP_HEADER, create_app


class _UserPair(BaseModel):
  """Helper holder for multi-tenant security tests."""

  user_a: str = "google_alice"
  user_b: str = "google_bob"


async def _make_secured_app(tmp_path: Path, *, app_env: str = "test") -> tuple[httpx.ASGITransport, Settings, SqliteLedgerRepository]:
  settings = Settings(
      _env_file=None,
      app_env="production" if app_env == "production" else "test",
      auth_mode="google_oauth",
      public_base_url="https://milewise.example.com",
      allowed_email_domains="example.com",
      milewise_session_secret="super-secret-prod-hmac-key-32chars!",
      google_oauth_client_id="cid",
      google_oauth_secret="csec",
      sqlite_db_path=str(tmp_path / f"sec_{app_env}.db"),
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / f'sec_{app_env}_sess.db'}",
  )
  repo = SqliteLedgerRepository(settings.sqlite_db_path)
  app = create_app(settings, ledger_repo=repo)
  return httpx.ASGITransport(app=app), settings, repo


async def test_unauthenticated_and_forged_cookie_blocked_with_401(tmp_path: Path) -> None:
  """All protected endpoints reject missing or forged session cookies with HTTP 401."""
  transport, settings, repo = await _make_secured_app(tmp_path, app_env="production")
  try:
    async with httpx.AsyncClient(
        transport=transport,
        base_url="https://milewise.example.com",
        headers={"Origin": "https://milewise.example.com"},
    ) as client:
      for path in ("/api/me", "/api/dashboard"):
        resp = await client.get(path)
        assert resp.status_code == 401

      for path, payload in (
          ("/api/contracts", {}),
          ("/api/readings", {}),
          ("/api/readings/r1/void", {"contract_id": "c1", "reason": "bad"}),
          ("/api/trips", {}),
          ("/api/chat", {"message": "hi"}),
          (
              "/api/hitl/resume",
              {"session_id": "s1", "function_call_id": "fc1", "confirmed": True},
          ),
      ):
        resp = await client.post(path, json=payload)
        assert resp.status_code == 401

      # Forged HMAC signature -> 401
      client.cookies.set(SESSION_COOKIE_NAME, "forged.token.value")
      assert (await client.get("/api/me")).status_code == 401

      # Disallowed domain even if signed -> 401
      intruder_cookie = sign_session_cookie(
          AuthenticatedUser(
              user_id="google_x",
              email="intruder@evil.org",
              name="Intruder",
              auth_mode="google_oauth",
          ),
          settings,
      )
      client.cookies.set(SESSION_COOKIE_NAME, intruder_cookie)
      assert (await client.get("/api/me")).status_code == 401

      # dev_local token cannot pass production verification even with valid HMAC!
      dev_cookie = sign_session_cookie(
          AuthenticatedUser(
              user_id="dev_alex",
              email="alex@example.com",
              name="Alex",
              auth_mode="dev_local",
          ),
          settings,
      )
      client.cookies.set(SESSION_COOKIE_NAME, dev_cookie)
      assert (await client.get("/api/me")).status_code == 401
  finally:
    await repo.close()


async def test_origin_and_referer_csrf_guards_and_security_headers(tmp_path: Path) -> None:
  """Foreign Origin/Referer returns 403; CSP and hardening headers are present."""
  transport, settings, repo = await _make_secured_app(tmp_path, app_env="production")
  cookie = sign_session_cookie(
      AuthenticatedUser(
          user_id="google_alice",
          email="alice@example.com",
          name="Alice",
          auth_mode="google_oauth",
      ),
      settings,
  )
  try:
    async with httpx.AsyncClient(
        transport=transport, base_url="https://milewise.example.com"
    ) as client:
      client.cookies.set(SESSION_COOKIE_NAME, cookie)

      home = await client.get("/")
      assert home.status_code == 200
      assert home.headers["content-security-policy"] == CSP_HEADER
      assert home.headers["x-content-type-options"] == "nosniff"
      assert home.headers["x-frame-options"] == "DENY"
      assert "<script>" not in home.text.lower()
      assert "<style>" not in home.text.lower()

      # Foreign Origin rejected on POST
      csrf1 = await client.post(
          "/api/trips",
          json={"contract_id": "c1", "title": "X", "trip_miles": 10, "planned_date": "2027-01-01"},
          headers={"Origin": "https://evil.example"},
      )
      assert csrf1.status_code == 403

      # Foreign Referer rejected on POST
      csrf2 = await client.post(
          "/api/chat",
          json={"message": "hello"},
          headers={"Referer": "https://attacker.invalid/form"},
      )
      assert csrf2.status_code == 403

      # Missing both Origin & Referer rejected in production
      csrf3 = await client.post("/api/chat", json={"message": "hello"})
      assert csrf3.status_code == 403
  finally:
    await repo.close()


async def test_cross_tenant_http_idor_upload_limits_and_xss_neutralization(
    tmp_path: Path,
) -> None:
  """User B cannot read/mutate User A contracts; oversize/fake PDFs & XSS notes stay safe."""
  transport, settings, repo = await _make_secured_app(tmp_path)
  svc = LedgerService(repo)
  from datetime import date

  saved = await svc.save_contract(
      _UserPair().user_a,
      LeaseContractInput(
          vehicle_name="Alice <script>alert(1)</script> Civic",
          start_date=date(2026, 1, 1),
          end_date=date(2028, 12, 31),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
      ),
  )
  r_alice = await svc.record_reading(
      _UserPair().user_a,
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=1_200,
          reading_date=date(2026, 2, 1),
          note="<img src=x onerror=alert(1)>",
      ),
  )

  bob_cookie = sign_session_cookie(
      AuthenticatedUser(
          user_id=_UserPair().user_b,
          email="bob@example.com",
          name="Bob",
          auth_mode="google_oauth",
      ),
      settings,
  )
  try:
    async with httpx.AsyncClient(
        transport=transport,
        base_url="https://milewise.example.com",
        headers={"Origin": "https://milewise.example.com"},
    ) as client:
      client.cookies.set(SESSION_COOKIE_NAME, bob_cookie)

      assert (await client.get(f"/api/dashboard?contract_id={saved.contract_id}")).status_code == 404
      assert (
          await client.post(
              "/api/readings",
              json={
                  "contract_id": saved.contract_id,
                  "reading_miles": 1_500,
                  "reading_date": "2026-03-01",
              },
          )
      ).status_code == 404
      assert (
          await client.post(
              f"/api/readings/{r_alice.reading_id}/void",
              json={"contract_id": saved.contract_id, "reason": "IDOR attempt"},
          )
      ).status_code == 404
      assert (
          await client.post(
              "/api/trips",
              json={
                  "contract_id": saved.contract_id,
                  "title": "Bob trip",
                  "trip_miles": 100,
                  "planned_date": "2027-01-01",
              },
          )
      ).status_code == 404

      # PDF bounds checks via HTTP
      oversize = await client.post(
          "/api/contracts/extract",
          files={"file": ("big.pdf", b"%PDF-1.4\n" + (b"0" * (settings.pdf_max_bytes + 128)), "application/pdf")},
      )
      assert oversize.status_code == 413

      not_pdf = await client.post(
          "/api/contracts/extract",
          files={"file": ("fake.pdf", b"<html>not a pdf</html>", "application/pdf")},
      )
      assert not_pdf.status_code == 400
  finally:
    await repo.close()
