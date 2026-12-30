"""Headless Playwright browser E2E test across 5 viewports and interactive workflows."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
from collections.abc import AsyncGenerator
from datetime import date, timedelta
from pathlib import Path

import httpx
import uvicorn
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.sessions import DatabaseSessionService
from google.genai import types

from app.config import Settings
from app.models.schemas import (
  LeaseContractInput,
  OdometerEntryInput,
  PlannedTripInput,
  VoidCorrectionInput,
)
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository
from app.version import APP_VERSION
from dashboard.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
SAMPLE_PDF = PROJECT_ROOT / "samples" / "synthetic_lease_contract.pdf"

_PW_RUNNER = r'''
import json, sys
from playwright.sync_api import sync_playwright

cfg = json.loads(sys.argv[1])
base_url = cfg["base_url"]
app_version = cfg["app_version"]
sample_pdf = cfg["sample_pdf"]
viewports = [(1280, 800), (1920, 1080), (2560, 1440), (3840, 2160), (390, 844)]

with sync_playwright() as p:
  browser = p.chromium.launch(headless=True)
  try:
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    console_errors = []
    page_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: page_errors.append(str(e)))

    # 1. Authenticate via dev_local sign-in link
    page.goto(base_url, wait_until="networkidle")
    page.click("#auth-gate-btn")
    page.wait_for_selector("#kpi-driven", state="visible", timeout=10000)

    badge_text = page.locator("#env-version-badge").inner_text().strip()
    assert badge_text == f"v{app_version}", f"Expected v{app_version}, got {badge_text}"
    assert page.locator("#stale-banner").is_visible(), "Expected stale odometer banner"
    assert page.locator("#mileage-gauge-svg path").count() >= 2, "Expected semi-arc gauge paths"

    # Month-over-Month chart renders interactive bars + hover tooltip, then Burn-Down switches cleanly
    assert page.locator("#burn-down-svg rect[data-month-key]").count() >= 1, "Expected MoM bars"
    page.locator("#burn-down-svg rect[data-month-key]").first.hover()
    page.wait_for_selector("#chart-tooltip", state="visible", timeout=3000)
    page.click("[data-chart-mode='cumulative']")
    assert page.locator("#burn-down-svg line").count() >= 4, "Expected burn-down chart lines"
    page.click("[data-chart-mode='mom']")

    # Copilot rail collapses and restores cleanly
    page.click("#copilot-toggle-btn")
    assert page.locator("#copilot-rail").is_hidden()
    page.click("#copilot-toggle-btn")
    assert page.locator("#copilot-rail").is_visible()

    assert page.locator("link[rel='manifest']").count() == 1, "Expected PWA manifest link"
    assert page.locator("#quick-odo-scan-btn").is_visible(), "Expected ephemeral camera scan trigger"

    # Check zero em dashes in visible UI copy
    body_text = page.evaluate("() => document.body.innerText")
    assert "\u2014" not in body_text, "Found forbidden em dash in UI text"

    # Switch to Buyout & What-If subview -> interactive slider & 3-row matrix
    page.click("#subview-btn-whatif")
    page.wait_for_selector("#decision-matrix-body tr", state="visible", timeout=5000)
    assert page.locator("#decision-matrix-body tr").count() == 3, "Expected 3 lease-end comparison rows"
    page.locator("#whatif-trip-slider").fill("1000")
    page.locator("#whatif-trip-slider").dispatch_event("input")
    assert "+1,000 mi" in page.locator("#whatif-trip-val").inner_text()
    page.click("#subview-btn-chart")

    # Check all 5 viewports in BOTH Daylight and Night Drive themes for zero overflow
    for theme_idx in range(2):
      for w, h in viewports:
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(80)
        dims = page.evaluate("() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })")
        assert dims["sw"] <= dims["iw"], f"Horizontal overflow (theme_idx={theme_idx}) at {w}x{h}: {dims}"
        if w == 390:
          overlap = page.evaluate("""() => {
            const a = document.querySelector('.brand-group')?.getBoundingClientRect();
            const b = document.querySelector('.nav-actions')?.getBoundingClientRect();
            if (!a || !b) return false;
            return Math.min(a.right, b.right) > Math.max(a.left, b.left) && Math.min(a.bottom, b.bottom) > Math.max(a.top, b.top);
          }""")
          assert not overlap, "Header brand-group and nav-actions overlapped at 390px"
      if theme_idx == 0:
        page.set_viewport_size({"width": 1280, "height": 800})
        page.click("#theme-toggle-btn")
        assert page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "dark"

    # Toggle back to Daylight cleanly
    page.set_viewport_size({"width": 1280, "height": 800})
    page.click("#theme-toggle-btn")
    assert page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "light"

    # 3. Switch to Ledger & Trips subview -> verify XSS note safety, search, and Expand All Notes
    page.click("#subview-btn-ledger")
    page.wait_for_selector("#ledger-tbody tr", state="visible", timeout=5000)
    page.locator(".note-toggle", has_text="View note").first.click()
    assert page.evaluate("() => window.__xss === undefined"), "Stored XSS executed!"
    page.click("#expand-all-notes-btn")
    assert page.locator(".note-detail").count() >= 2
    page.fill("#ledger-search", "coastal")
    assert page.locator("#ledger-tbody tr").count() == 1
    page.fill("#ledger-search", "")
    page.locator("button[data-filter='voided']").click()
    assert page.locator("#ledger-tbody tr").count() == 1
    page.locator("button[data-filter='all']").click()
    page.locator("th button[data-sort='miles']").click()

    # 4. Two-step anomalous Log Odometer flow in browser UI
    page.click("#open-log-btn")
    page.fill("#r-miles", "18420")
    page.fill("#r-date", "2026-12-29")
    page.fill("#r-note", "Browser test log")
    page.click("#r-submit-btn")
    page.wait_for_selector("#r-anomaly-box", state="visible", timeout=5000)
    page.check("#r-confirm-anomaly")
    page.click("#r-submit-btn")
    page.wait_for_selector("#reading-dialog", state="hidden", timeout=5000)

    # 5a. Two rapid first messages must share one server session (no split conversation)
    chat_posts = []
    page.on(
        "request",
        lambda r: chat_posts.append(json.loads(r.post_data or "{}"))
        if r.method == "POST" and r.url.endswith("/api/chat")
        else None,
    )
    page.fill("#chat-input", "Quick hello one")
    page.click("#chat-submit-btn")
    page.fill("#chat-input", "Quick hello two")
    page.click("#chat-submit-btn")
    for _ in range(100):
      if len(chat_posts) >= 2 and page.locator("#chat-typing").is_hidden():
        break
      page.wait_for_timeout(100)
    assert len(chat_posts) == 2, f"Expected 2 chat posts, got {chat_posts}"
    assert chat_posts[0]["session_id"] is None, "First message should create the session"
    assert chat_posts[1]["session_id"], "Second rapid message must reuse the first session id"
    assert page.locator("#hitl-container .hitl-card").count() == 0
    assert page.locator("#chat-list .md-table").count() >= 1, "Expected formatted Markdown table in chat"
    assert page.locator("#chat-list .md-body strong").count() >= 1, "Expected formatted bold text in chat"
    assert page.evaluate("() => window.__xss_chat === undefined"), "Chat Markdown rendered raw HTML/XSS!"
    page.click("#subview-btn-chart")

    # 5. Quick prompt chip triggers Chat -> HITL confirmation card -> Approve
    assert page.locator("[data-chat-prompt]").count() == 4
    assert page.locator("#chat-typing-list").count() == 1
    page.fill("#chat-input", "Save second lease contract")
    page.click("#chat-submit-btn")
    page.wait_for_selector("#hitl-container .hitl-card button.btn-primary", state="visible", timeout=10000)
    assert "Expires after 10 more messages" in page.locator("#hitl-container .hitl-card").inner_text()
    page.click("#hitl-container .hitl-card button.btn-primary")
    page.wait_for_timeout(500)
    assert page.locator("#hitl-container .hitl-card").count() == 0, "HITL card should clear after approval"
    assert page.locator("#chat-typing").is_hidden(), "Typing status should clear after queue drains"

    # 6. Upload Contract PDF tab -> Extract Terms
    page.click("#tab-btn-upload")
    page.set_input_files("#pdf-file", sample_pdf)
    page.click("#pdf-extract-btn")
    page.wait_for_function("() => document.getElementById('c-vehicle').value.length > 0", timeout=5000)

    # 7. User Guide tab renders TOC + 5 workflow sections safely
    page.click("#tab-btn-guide")
    page.wait_for_selector("#guide-sections article", state="visible", timeout=5000)
    assert page.locator("#guide-sections article").count() == 5
    assert page.locator("#guide-toc button").count() == 5

    assert not console_errors, f"Console errors: {console_errors}"
    assert not page_errors, f"Page errors: {page_errors}"
  finally:
    browser.close()
print("PLAYWRIGHT_E2E_OK")
'''


class _PlaywrightFakeLlm(BaseLlm):
  """Deterministic LLM emitting a paused save_lease_contract call for UI HITL E2E."""

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    last = llm_request.contents[-1] if llm_request.contents else None
    parts = list(last.parts or []) if last else []
    fr_names = {
        getattr(getattr(p, "function_response", None), "name", None)
        for p in parts
        if getattr(p, "function_response", None) is not None
    }
    last_text = " ".join(str(getattr(p, "text", "") or "") for p in parts)
    if "calculate_mileage_projection" in fr_names or (not fr_names and "hello" in last_text.lower()):
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      text=(
                          "### Lease Summary\n"
                          "Hello from **MileWise** concierge.\n\n"
                          "| Option | Cost |\n"
                          "| --- | --- |\n"
                          "| Pre-Buy | $1,655 |\n\n"
                          "- Safe text check: <img src=x onerror=window.__xss_chat=1>"
                      )
                  )
              ],
          ),
          partial=False,
      )
      return
    if fr_names:
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[types.Part(text="Approved and saved new contract to ledger.")],
          ),
          partial=False,
      )
      return
    yield LlmResponse(
        content=types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(
                        id="fc-e2e-save",
                        name="save_lease_contract",
                        args={
                            "vehicle_name": "2027 Outback Touring",
                            "start_date": "2027-01-01",
                            "end_date": "2029-12-31",
                            "duration_months": 36,
                            "total_miles_allowed": 30_000,
                            "excess_mile_rate_usd": 0.20,
                            "start_odometer": 12,
                        },
                    )
                )
            ],
        ),
        partial=False,
    )


def _find_free_port() -> int:
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.bind(("127.0.0.1", 0))
    return int(s.getsockname()[1])


def _resolve_playwright_python() -> str:
  """Return a Python interpreter that can import playwright.sync_api."""
  try:
    import playwright.sync_api  # noqa: F401
    return sys.executable
  except ImportError as exc:
    fallback = "/usr/bin/python3"
    probe = subprocess.run(
        [fallback, "-c", "import playwright.sync_api"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode == 0:
      return fallback
    raise RuntimeError(
        "Playwright is not installed in either virtualenv or /usr/bin/python3."
    ) from exc


async def test_e2e_dashboard_playwright_five_viewports_and_workflows(tmp_path: Path) -> None:
  """Launch live uvicorn dashboard and verify UI/XSS/HITL/PDF across 5 viewports."""
  port = _find_free_port()
  base_url = f"http://127.0.0.1:{port}"
  settings = Settings(
      _env_file=None,
      app_env="development",
      auth_mode="dev_local",
      public_base_url=base_url,
      sqlite_db_path=str(tmp_path / "e2e.db"),
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'e2e_sess.db'}",
  )
  repo = SqliteLedgerRepository(settings.sqlite_db_path)
  svc = LedgerService(repo)
  uid = "dev_alex_driver"

  # Seed synthetic driver with worked-example numbers + >30d stale checkpoint + XSS note
  today = date.today()
  saved = await svc.save_contract(
      uid,
      LeaseContractInput(
          vehicle_name="2026 Civic Touring",
          start_date=today - timedelta(days=365),
          end_date=today + timedelta(days=730),
          duration_months=36,
          total_miles_allowed=36_000,
          excess_mile_rate_usd=0.25,
          start_odometer=50,
          residual_value_usd=24_000,
          disposition_fee_usd=395,
          purchase_option_fee_usd=300,
      ),
  )
  await svc.record_reading(
      uid,
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=6_850,
          reading_date=today - timedelta(days=185),
          note="Mid-year coastal trip checkpoint",
      ),
  )
  dup = await svc.record_reading(
      uid,
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=8_650,
          reading_date=today - timedelta(days=180),
          note="Duplicate service receipt",
      ),
      allow_anomaly=True,
  )
  await svc.void_or_correct_reading(
      uid,
      VoidCorrectionInput(
          contract_id=saved.contract_id,
          target_reading_id=dup.reading_id,
          reason="Voided duplicate service ticket",
      ),
  )
  await svc.record_reading(
      uid,
      OdometerEntryInput(
          contract_id=saved.contract_id,
          reading_miles=14_050,
          reading_date=today - timedelta(days=35),
          note="<img src=x onerror=window.__xss=1> Inert XSS verification note",
      ),
  )
  await svc.add_planned_trip(
      uid,
      PlannedTripInput(
          contract_id=saved.contract_id,
          title="Winter Mountain Trip",
          trip_miles=1_000,
          planned_date=today + timedelta(days=45),
      ),
  )
  await repo.close()

  app_repo = SqliteLedgerRepository(settings.sqlite_db_path)
  fake_llm = _PlaywrightFakeLlm(model="fake-flash")
  app = create_app(
      settings,
      ledger_repo=app_repo,
      session_service=DatabaseSessionService(db_url=settings.session_db_url),
      flash_model_override=fake_llm,
      pro_model_override=fake_llm,
      summarizer_llm=fake_llm,
  )

  server = uvicorn.Server(
      uvicorn.Config(app=app, host="127.0.0.1", port=port, log_level="warning")
  )
  thread = threading.Thread(target=server.run, daemon=True)
  thread.start()

  try:
    async with httpx.AsyncClient() as probe:
      for _ in range(40):
        try:
          r = await probe.get(f"{base_url}/health")
          if r.status_code == 200:
            break
        except httpx.HTTPError:
          await asyncio.sleep(0.1)
      else:
        raise TimeoutError("Timed out waiting for E2E uvicorn server.")

    py_bin = _resolve_playwright_python()
    payload = json.dumps(
        {
            "base_url": base_url,
            "app_version": APP_VERSION,
            "sample_pdf": str(SAMPLE_PDF),
        }
    )
    proc = await asyncio.to_thread(
        subprocess.run,
        [py_bin, "-c", _PW_RUNNER, payload],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"Playwright E2E failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    assert "PLAYWRIGHT_E2E_OK" in proc.stdout
  finally:
    server.should_exit = True
    thread.join(timeout=5)
    await repo.close()
