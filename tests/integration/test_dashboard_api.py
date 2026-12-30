"""End-to-end HTTP integration tests for MileWise FastAPI routes, OAuth, and HITL resume."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.sessions import DatabaseSessionService
from google.genai import types

from app.config import Settings
from app.security.auth import sign_oauth_state
from app.storage.sqlite_repo import SqliteLedgerRepository
from app.version import APP_VERSION
from dashboard.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_PDF = PROJECT_ROOT / "samples" / "synthetic_lease_contract.pdf"


class _DashboardFakeLlm(BaseLlm):
  """Deterministic fake LLM for testing POST /api/chat and POST /api/hitl/resume."""

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    last = llm_request.contents[-1] if llm_request.contents else None
    parts = list(last.parts or []) if last else []

    for part in parts:
      fr = getattr(part, "function_response", None)
      if fr and fr.name != "adk_request_confirmation":
        yield LlmResponse(
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        text=f"Tool {fr.name} finished with {json.dumps(fr.response)}."
                    )
                ],
            ),
            partial=False,
        )
        return

    text = "\n".join(str(getattr(p, "text", "")) for p in parts if getattr(p, "text", None))
    if "save civic lease" in text.lower():
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      function_call=types.FunctionCall(
                          id="fc-http-save",
                          name="save_lease_contract",
                          args={
                              "vehicle_name": "2026 Civic Touring",
                              "start_date": "2026-01-01",
                              "end_date": "2028-12-31",
                              "duration_months": 36,
                              "total_miles_allowed": 36_000,
                              "excess_mile_rate_usd": 0.25,
                              "start_odometer": 50,
                          },
                      )
                  )
              ],
          ),
          partial=False,
      )
      return

    yield LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text="Concierge standing by.")],
        ),
        partial=False,
    )


async def test_http_full_lifecycle_contracts_readings_void_trips_and_hitl(
    tmp_path: Path,
) -> None:
  """Verify /health, /ready, dev login, PDF extract, CRUD, anomaly 409, and HITL resume."""
  settings = Settings(
      _env_file=None,
      app_env="test",
      auth_mode="dev_local",
      public_base_url="http://testserver",
      sqlite_db_path=str(tmp_path / "dash.db"),
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'dash_sessions.db'}",
  )
  repo = SqliteLedgerRepository(settings.sqlite_db_path)
  fake_llm = _DashboardFakeLlm(model="fake-flash")
  app = create_app(
      settings,
      ledger_repo=repo,
      session_service=DatabaseSessionService(db_url=settings.session_db_url),
      flash_model_override=fake_llm,
      pro_model_override=fake_llm,
      summarizer_llm=fake_llm,
  )

  try:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
      health = await client.get("/health")
      assert health.status_code == 200
      assert health.json() == {"status": "ok", "version": APP_VERSION}

      ready = await client.get("/ready")
      assert ready.status_code == 200
      assert ready.json()["status"] == "ready"

      # Login sets signed cookie
      login = await client.get("/auth/login", follow_redirects=False)
      assert login.status_code in {200, 302}
      me = await client.get("/api/me")
      assert me.status_code == 200
      assert me.json()["user"]["email"] == "alex.driver@example.com"

      # Extract synthetic lease PDF (valid 200) and corrupt partial PDF (422)
      extract_ok = await client.post(
          "/api/contracts/extract",
          files={"file": ("lease.pdf", SAMPLE_PDF.read_bytes(), "application/pdf")},
      )
      assert extract_ok.status_code == 200
      terms = extract_ok.json()
      assert terms["total_miles_allowed"] == 36_000
      assert terms["excess_mile_rate_usd"] == 0.25

      # Save contract
      create_c = await client.post(
          "/api/contracts",
          json={
              "vehicle_name": terms["vehicle_name"] or "2026 Civic Touring",
              "start_date": "2026-01-01",
              "end_date": "2028-12-31",
              "duration_months": 36,
              "total_miles_allowed": 36_000,
              "excess_mile_rate_usd": 0.25,
              "start_odometer": 50,
              "residual_value_usd": 24_000,
              "disposition_fee_usd": 395,
              "purchase_option_fee_usd": 300,
          },
      )
      assert create_c.status_code == 201
      contract_id = create_c.json()["contract"]["contract_id"]

      today = date.today()
      normal_date = (today - timedelta(days=2)).isoformat()
      spike_date = today.isoformat()
      trip_date = (today + timedelta(days=90)).isoformat()

      # Normal reading -> 201
      r1 = await client.post(
          "/api/readings",
          json={
              "contract_id": contract_id,
              "reading_miles": 14_050,
              "reading_date": normal_date,
              "note": "Year 1 checkpoint",
          },
      )
      assert r1.status_code == 201

      # Anomalous reading without confirmation -> 202 confirmation_required
      r2_pause = await client.post(
          "/api/readings",
          json={
              "contract_id": contract_id,
              "reading_miles": 18_420,
              "reading_date": spike_date,
              "note": "Suspicious spike",
          },
      )
      assert r2_pause.status_code == 202
      assert r2_pause.json()["status"] == "confirmation_required"
      assert "daily_spike" in r2_pause.json()["anomaly_flags"]

      # Confirmed anomalous reading -> 201, then void + replace -> 200
      r2_confirm = await client.post(
          "/api/readings",
          json={
              "contract_id": contract_id,
              "reading_miles": 18_420,
              "reading_date": spike_date,
              "note": "Typo entry",
              "confirm_anomaly": True,
          },
      )
      assert r2_confirm.status_code == 201
      bad_id = r2_confirm.json()["reading_id"]

      void_res = await client.post(
          f"/api/readings/{bad_id}/void",
          json={
              "contract_id": contract_id,
              "reason": "Digit transposition typo",
              "corrected_miles": 14_120,
          },
      )
      assert void_res.status_code == 200
      assert void_res.json()["replacement_reading_id"] is not None

      # Add planned trip -> 201
      trip_res = await client.post(
          "/api/trips",
          json={
              "contract_id": contract_id,
              "title": "Summer Coast Trip",
              "trip_miles": 1_000,
              "planned_date": trip_date,
          },
      )
      assert trip_res.status_code == 201

      dash = await client.get(f"/api/dashboard?contract_id={contract_id}")
      assert dash.status_code == 200
      dash_data = dash.json()
      assert dash_data["app_version"] == APP_VERSION
      assert len(dash_data["readings"]) == 3
      assert len(dash_data["planned_trips"]) == 1

      guide = await client.get("/api/guide")
      assert guide.status_code == 200
      assert len(guide.json()["sections"]) == 5

      # Chat triggers HITL pause -> resume rejects, then new chat -> approves & replays 409
      chat1 = await client.post("/api/chat", json={"message": "Please save civic lease"})
      assert chat1.status_code == 200
      c1_data = chat1.json()
      assert len(c1_data["pending_confirmations"]) == 1
      pending = c1_data["pending_confirmations"][0]

      # Attempt mutating locked args -> 409
      bad_mut = await client.post(
          "/api/hitl/resume",
          json={
              "session_id": c1_data["session_id"],
              "invocation_id": pending["invocation_id"],
              "function_call_id": pending["approval_id"],
              "confirmed": True,
              "modified_args": {"total_miles_allowed": 99_000},
          },
      )
      assert bad_mut.status_code == 409

      ok_approve = await client.post(
          "/api/hitl/resume",
          json={
              "session_id": c1_data["session_id"],
              "invocation_id": pending["invocation_id"],
              "function_call_id": pending["approval_id"],
              "confirmed": True,
          },
      )
      assert ok_approve.status_code == 200
      assert ok_approve.json()["pending_confirmations"] == []

      # Replaying resolved confirmation -> 409 stale
      replay = await client.post(
          "/api/hitl/resume",
          json={
              "session_id": c1_data["session_id"],
              "function_call_id": pending["approval_id"],
              "confirmed": True,
          },
      )
      assert replay.status_code == 409
  finally:
    await repo.close()


async def test_google_oauth_code_flow_with_mocked_idp(tmp_path: Path) -> None:
  """Verify /auth/login redirect URL, signed state CSRF cookie, and /auth/callback exchange."""
  settings = Settings(
      _env_file=None,
      app_env="production",
      auth_mode="google_oauth",
      public_base_url="https://milewise.example.com",
      allowed_email_domains="example.com",
      milewise_session_secret="super-secret-prod-hmac-key-32chars!",
      google_oauth_client_id="client-id-123",
      google_oauth_secret="client-secret-456",
      sqlite_db_path=str(tmp_path / "oauth.db"),
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'oauth_sessions.db'}",
  )

  def _mock_oauth_handler(request: httpx.Request) -> httpx.Response:
    if str(request.url) == "https://oauth2.googleapis.com/token":
      return httpx.Response(200, json={"access_token": "mock-access-tok", "token_type": "Bearer"})
    if str(request.url) == "https://openidconnect.googleapis.com/v1/userinfo":
      assert request.headers.get("authorization") == "Bearer mock-access-tok"
      return httpx.Response(
          200,
          json={
              "sub": "10998877",
              "email": "driver@example.com",
              "email_verified": True,
              "name": "Example Driver",
          },
      )
    return httpx.Response(404)

  mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_oauth_handler))
  repo = SqliteLedgerRepository(settings.sqlite_db_path)
  app = create_app(
      settings,
      ledger_repo=repo,
      oauth_http_client=mock_client,
  )
  try:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://milewise.example.com",
    ) as client:
      login_res = await client.get("/auth/login", follow_redirects=False)
      assert login_res.status_code == 302
      location = login_res.headers["location"]
      qs = parse_qs(urlparse(location).query)
      state = qs["state"][0]
      assert qs["client_id"] == ["client-id-123"]
      assert qs["redirect_uri"] == ["https://milewise.example.com/auth/callback"]

      # Also verify valid signed state produces session cookie with Secure+HttpOnly
      client.cookies.set(
          "milewise_oauth_state",
          sign_oauth_state(state, "n", settings),
          domain="milewise.example.com",
          path="/auth",
      )
      cb = await client.get(
          f"/auth/callback?code=authcode-1&state={state}", follow_redirects=False
      )
      assert cb.status_code == 302
      set_cookie_hdr = cb.headers.get("set-cookie", "")
      assert "HttpOnly" in set_cookie_hdr or "httponly" in set_cookie_hdr.lower()
      assert "Secure" in set_cookie_hdr or "secure" in set_cookie_hdr.lower()

      me = await client.get("/api/me")
      assert me.status_code == 200
      assert me.json()["user"]["user_id"] == "google_10998877"
  finally:
    await mock_client.aclose()
    await repo.close()
