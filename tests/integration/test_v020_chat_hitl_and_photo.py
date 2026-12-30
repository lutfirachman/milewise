"""Integration tests covering v0.2.0 timeout/loop bounds, HITL error surfacing, dedupe, PWA & photo scan."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.sessions import DatabaseSessionService
from google.genai import types
from PIL import Image

import dashboard.main as dash_main
from app.config import Settings
from app.models.schemas import LeaseContractInput
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository
from dashboard.main import create_app


class _ScenarioLlm(BaseLlm):
  """Programmable fake LLM driving error-on-resume, duplicate gates, timeouts, and photo scan."""

  mode: str = "duplicate_gate"

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    last = llm_request.contents[-1] if llm_request.contents else None
    parts = list(last.parts or []) if last else []

    if self.mode == "slow_hang":
      await asyncio.sleep(0.5)
      yield LlmResponse(
          content=types.Content(role="model", parts=[types.Part(text="Too slow")]),
          partial=False,
      )
      return

    if self.mode == "raise_error":
      raise RuntimeError("Simulated upstream LLM outage")

    if self.mode == "photo_scan":
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      text=json.dumps(
                          {
                              "reading_miles": 14_820,
                              "raw_value": 14_820,
                              "unit": "miles",
                              "confidence": "high",
                              "notes": "Crisp odometer digits",
                          }
                      )
                  )
              ],
          ),
          partial=False,
      )
      return

    for p in parts:
      fr = getattr(p, "function_response", None)
      if fr and fr.name != "adk_request_confirmation":
        resp_dict = dict(fr.response or {}) if isinstance(fr.response, dict) else {}
        if resp_dict.get("status") == "error":
          yield LlmResponse(
              content=types.Content(
                  role="model",
                  parts=[types.Part(text=f"Tool failed: {resp_dict.get('error')}")],
              ),
              partial=False,
          )
          return
        if resp_dict.get("status") == "already_pending":
          yield LlmResponse(
              content=types.Content(
                  role="model",
                  parts=[types.Part(text="Pending approval already queued; here is your budget answer.")],
              ),
              partial=False,
          )
          return

    text = "\n".join(str(getattr(p, "text", "")) for p in parts if getattr(p, "text", None)).lower()

    if self.mode == "save_once" or ("queue save" in text or "ask budget" in text):
      # LLM tries to emit the exact same save_lease_contract call twice across turns
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      function_call=types.FunctionCall(
                          id="fc-dup-save",
                          name="save_lease_contract",
                          args={
                              "vehicle_name": "2028 Example EV",
                              "start_date": "2027-01-01",
                              "end_date": "2028-12-31",
                              "duration_months": 24,
                              "total_miles_allowed": 24_000,
                              "excess_mile_rate_usd": 0.25,
                              "start_odometer": 10,
                          },
                      )
                  )
              ],
          ),
          partial=False,
      )
      return

    if self.mode == "bad_resume_trip":
      # Trigger save_lease_contract first OR add_planned_trip with impossible post-lease date
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      function_call=types.FunctionCall(
                          id="fc-bad-trip",
                          name="add_planned_trip",
                          args={
                              "contract_id": "c_missing_for_resume",
                              "title": "Broken Trip",
                              "trip_miles": 250,
                              "planned_date": (date.today() + timedelta(days=30)).isoformat(),
                          },
                      )
                  )
              ],
          ),
          partial=False,
      )
      return

    yield LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text="Done.")]),
        partial=False,
    )


@asynccontextmanager
async def _authed_client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
  async with httpx.AsyncClient(
      transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
      base_url="http://testserver",
      headers={"Origin": "http://testserver"},
  ) as client:
    await client.get("/auth/login", headers={"accept": "application/json"})
    yield client


async def test_duplicate_pending_dedupe_hitl_error_surfacing_pwa_and_photo(
    tmp_path: Path,
) -> None:
  """Verify P0-4 ok:false error propagation, P0-5 duplicate gate block, PWA & photo scan."""
  settings = Settings(
      _env_file=None,
      app_env="test",
      auth_mode="dev_local",
      public_base_url="http://testserver",
      sqlite_db_path=str(tmp_path / "v020.db"),
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'v020_sess.db'}",
  )
  repo = SqliteLedgerRepository(settings.sqlite_db_path)
  svc = LedgerService(repo)
  today = date.today()
  await svc.save_contract(
      "dev_alex_driver",
      LeaseContractInput(
          vehicle_name="2027 Example Sedan",
          start_date=today - timedelta(days=30),
          end_date=today + timedelta(days=700),
          duration_months=24,
          total_miles_allowed=24_000,
          excess_mile_rate_usd=0.25,
          start_odometer=10,
      ),
  )

  flash_llm = _ScenarioLlm(model="fake-flash", mode="save_once")
  pro_llm = _ScenarioLlm(model="fake-pro", mode="photo_scan")
  app = create_app(
      settings,
      ledger_repo=repo,
      session_service=DatabaseSessionService(db_url=settings.session_db_url),
      flash_model_override=flash_llm,
      pro_model_override=pro_llm,
      summarizer_llm=flash_llm,
  )

  try:
    async with _authed_client(app) as client:
      # 1. PWA manifest & sw.js routes + strict no-api cache invariant
      manifest_resp = await client.get("/manifest.json")
      assert manifest_resp.status_code == 200
      assert manifest_resp.json()["short_name"] == "MileWise"

      sw_resp = await client.get("/sw.js")
      assert sw_resp.status_code == 200
      assert sw_resp.headers.get("service-worker-allowed") == "/"
      assert 'url.pathname.startsWith("/api/")' in sw_resp.text

      # 2. Ephemeral camera photo scan endpoint
      img = Image.new("RGB", (48, 24), color=(15, 25, 35))
      buf = io.BytesIO()
      img.save(buf, format="PNG")
      scan_ok = await client.post(
          "/api/readings/extract-photo",
          files={"file": ("odo.png", buf.getvalue(), "image/png")},
      )
      assert scan_ok.status_code == 200
      assert scan_ok.json()["reading_miles"] == 14_820

      scan_bad = await client.post(
          "/api/readings/extract-photo",
          files={"file": ("bad.bin", b"not-an-image", "image/jpeg")},
      )
      assert scan_bad.status_code == 400

      # 3. P0-5: Turn 1 pauses save_lease_contract; Turn 2 re-emitting same gate is blocked by PolicyPlugin
      t1 = await client.post("/api/chat", json={"message": "Queue save"})
      assert t1.status_code == 200
      t1_data = t1.json()
      assert len(t1_data["pending_confirmations"]) == 1
      # P1-3: non-empty summary when model didn't emit text directly
      assert "save_lease_contract" in t1_data["reply"] or "Confirm" in t1_data["reply"]

      t2 = await client.post(
          "/api/chat",
          json={"session_id": t1_data["session_id"], "message": "Ask budget"},
      )
      assert t2.status_code == 200
      t2_data = t2.json()
      assert len(t2_data["pending_confirmations"]) == 1
      assert "already queued" in t2_data["reply"].lower()

      # 4. P0-4: Failed tool on /api/hitl/resume returns ok=False and scrubbed error
      flash_llm.mode = "bad_resume_trip"
      t3 = await client.post("/api/chat", json={"message": "Add broken trip"})
      assert t3.status_code == 200
      p_bad = t3.json()["pending_confirmations"][0]
      res_bad = await client.post(
          "/api/hitl/resume",
          json={
              "session_id": t3.json()["session_id"],
              "invocation_id": p_bad["invocation_id"],
              "function_call_id": p_bad["approval_id"],
              "confirmed": True,
          },
      )
      assert res_bad.status_code == 200
      assert res_bad.json()["ok"] is False
      assert "not found" in (res_bad.json()["error"] or "").lower()
  finally:
    await repo.close()


async def test_chat_timeout_504_and_exception_502(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
  """P0-1 & P1-9: Hung chat turns return JSON 504; crashes return safe JSON 502 + trace_id."""
  settings = Settings(
      _env_file=None,
      app_env="test",
      auth_mode="dev_local",
      public_base_url="http://testserver",
      sqlite_db_path=str(tmp_path / "err.db"),
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'err_sess.db'}",
  )
  repo = SqliteLedgerRepository(settings.sqlite_db_path)
  llm = _ScenarioLlm(model="fake-flash", mode="slow_hang")
  app = create_app(
      settings,
      ledger_repo=repo,
      session_service=DatabaseSessionService(db_url=settings.session_db_url),
      flash_model_override=llm,
      pro_model_override=llm,
      summarizer_llm=llm,
  )
  monkeypatch.setattr(dash_main, "_CHAT_TURN_TIMEOUT_SECONDS", 0.05)

  try:
    async with _authed_client(app) as client:
      r504 = await client.post("/api/chat", json={"message": "Hang please"})
      assert r504.status_code == 504
      assert r504.json()["trace_id"]

      monkeypatch.setattr(dash_main, "_CHAT_TURN_TIMEOUT_SECONDS", 5.0)
      llm.mode = "raise_error"
      r502 = await client.post("/api/chat", json={"message": "Crash please"})
      assert r502.status_code == 502
      assert "trace_id" in r502.json()
      assert "RuntimeError" not in r502.json()["detail"]
  finally:
    await repo.close()
