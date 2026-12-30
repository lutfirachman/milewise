"""MileWise FastAPI web dashboard serving ADK concierge, ledger APIs, and static SPA."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from google.adk.agents.invocation_context import LlmCallsLimitExceededError
from google.adk.agents.run_config import RunConfig
from google.adk.errors import StaleSessionError
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import Runner
from google.genai import types
from pydantic import BaseModel, Field

from app.agent import (
    PENDING_CONFIRMATION_MAX_AGE_SECONDS,
    PENDING_CONFIRMATION_MAX_TURNS,
    PdfLlmParser,
    build_confirmation_response_content,
    build_memory_service,
    build_milewise_app,
    build_session_service,
    extract_contract_ephemeral,
    extract_odometer_photo_ephemeral,
    extract_pending_confirmations,
    filter_active_pending_confirmations,
    is_raw_adk_confirmation_text,
)
from app.config import Settings, get_settings
from app.models.schemas import (
    ConflictError,
    InvalidImageError,
    InvalidPdfError,
    LeaseContractInput,
    NotFoundError,
    OdometerEntryInput,
    PayloadTooLargeError,
    PlannedTripInput,
    ValidationDomainError,
    VoidCorrectionInput,
)
from app.observability.logging import configure_json_logging, emit_structured_event
from app.observability.tracing import configure_tracing
from app.plugins.policy_plugin import make_confirmation_key
from app.security.auth import (
    OAUTH_STATE_COOKIE_NAME,
    OAUTH_STATE_MAX_AGE_SECONDS,
    SESSION_COOKIE_NAME,
    AuthenticatedUser,
    build_google_authorize_url,
    clear_session_cookie,
    exchange_google_code,
    require_authenticated_user,
    set_session_cookie,
    sign_oauth_state,
    verify_oauth_state,
    verify_origin_or_referer,
    verify_session_cookie,
)
from app.security.pii_redactor import PiiRedactor
from app.security.prompt_patterns import strip_memory_tags
from app.storage.firestore_repo import FirestoreLedgerRepository
from app.storage.repository import LedgerRepository
from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository
from app.version import APP_VERSION

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
GUIDE_IMAGES_DIR = PROJECT_ROOT / "docs" / "images"

_LOGGER = configure_json_logging(logger_name="milewise.dashboard")

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "manifest-src 'self'; "
    "worker-src 'self'"
)

_CHAT_TURN_TIMEOUT_SECONDS = 90.0
_MAX_CHAT_LLM_CALLS = 12
_PENDING_CONFIRMATION_MAX_AGE_SECONDS = PENDING_CONFIRMATION_MAX_AGE_SECONDS
_PENDING_CONFIRMATION_MAX_TURNS = PENDING_CONFIRMATION_MAX_TURNS


class ReadingCreateBody(OdometerEntryInput):
  """HTTP request body for logging an odometer reading with optional UI confirmation."""

  confirm_anomaly: bool = False


class VoidBody(BaseModel):
  """HTTP request body for voiding and optionally replacing a reading."""

  contract_id: str = Field(..., min_length=1)
  reason: str = Field(..., min_length=3, max_length=300)
  corrected_miles: int | None = Field(default=None, ge=0, le=999_999)
  corrected_date: str | None = None


class ChatRequestBody(BaseModel):
  """HTTP request body for concierge chat turns."""

  session_id: str | None = None
  contract_id: str | None = None
  message: str = Field(..., min_length=1, max_length=4_000)


class HitlResumeBody(BaseModel):
  """HTTP request body for approving or rejecting a paused tool confirmation."""

  session_id: str = Field(..., min_length=1)
  function_call_id: str = Field(..., min_length=1)
  confirmed: bool
  invocation_id: str | None = None
  modified_args: dict[str, Any] | None = None


def _build_repo(settings: Settings) -> LedgerRepository:
  """Select SQLite or Cloud Firestore LedgerRepository from runtime config."""
  if settings.ledger_backend == "firestore":
    return FirestoreLedgerRepository(
        project=settings.google_cloud_project or None,
        database=settings.firestore_database,
    )
  return SqliteLedgerRepository(settings.sqlite_db_path)


def _guide_sections() -> list[dict[str, Any]]:
  """Structured user guide sections rendered safely without HTML interpolation."""
  return [
      {
          "title": "1. Split Cockpit, Month-over-Month & Burn-Down",
          "image": "/guide-images/01-dashboard-overview.png",
          "caption": "4-KPI strip, semi-arc gauge, interactive MoM/Burn-Down SVG chart, and collapsible Copilot rail.",
          "steps": [
              "Review Miles Driven vs. Cap, Trailing Pace vs. Budget, Projected Maturity, and Turn-In Risk at the top.",
              "Hover Month-over-Month bars or switch to Cumulative Burn-Down (6M, 12M, All + Planned) to inspect monthly variance.",
              "Switch subviews (Pace & MoM Chart, Ledger & Trips, Buyout & What-If) while keeping Concierge & Approvals pinned or toggled.",
              "Use the Stale Odometer banner whenever your last check-in exceeds 30 days.",
          ],
      },
      {
          "title": "2. Ephemeral Lease PDF Parsing",
          "image": "/guide-images/02-contract-upload-review.png",
          "caption": "5 MB / 25-page in-memory parser with HITL confirmation before persistence.",
          "steps": [
              "Upload a digital lease PDF (up to 5 MB, 25 pages). Raw bytes are discarded immediately.",
              "Inspect or adjust extracted allowance, overage rate, residual value, and fees.",
              "Confirm Save Lease Contract to lock initial odometer and prorated daily budget.",
          ],
      },
      {
          "title": "3. Anomaly Detection & Immutable Void Log",
          "image": "/guide-images/03-odometer-ledger-void.png",
          "caption": "Filter readings, expand audit notes, or void and replace typos cleanly.",
          "steps": [
              "Entries triggering >300 mi/day spikes, 3x pace outliers, backwards reads, or digit transpositions pause for explicit confirmation.",
              "Filter the ledger by All, Active, Anomalous, or Voided and sort by Date, Miles, Delta, or Pace.",
              "Click Void / Correct on any entry to preserve full audit history with an optional replacement reading.",
          ],
      },
      {
          "title": "4. Concierge Chat & HITL Confirmation Cards",
          "image": "/guide-images/04-concierge-hitl-approval.png",
          "caption": "Tool-grounded financial comparisons and durable Approve / Reject action cards.",
          "steps": [
              "Ask the concierge to analyze a road trip or compare Turn-In vs. Pre-Buy vs. Lease Buyout.",
              "Every ledger mutation pauses for an Approve / Reject card before touching Firestore or SQLite.",
              "Unanswered approval cards expire on their own; each card shows how many messages or how long it has left.",
              "The concierge can recall habits you mentioned in earlier chats, but always recalculates mileage and costs.",
              "Sensitive identifiers such as VINs or emails are redacted before session or memory persistence.",
          ],
      },
      {
          "title": "5. Responsive & Accessible Everywhere",
          "image": "/guide-images/05-user-guide-mobile.png",
          "caption": "Adaptive desktop-to-mobile grid with WCAG AA contrast and keyboard focus states.",
          "steps": [
              "Layout adapts cleanly from 390px mobile screens up to 4K monitors without horizontal overflow.",
              "Navigate tabs, sort controls, and modals with full keyboard Tab/Enter focus indicators.",
          ],
      },
  ]


def _serialize_model(item: Any) -> dict[str, Any]:
  """Convert Pydantic model cleanly into JSON-safe dict."""
  if hasattr(item, "model_dump"):
    return item.model_dump(mode="json")
  return dict(item)


def _extract_reply_and_tools(
    events: list[Any],
    pending_confirmations: list[dict[str, Any]] | None = None,
    nested_tool_results: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
  """Collect model text reply and redacted tool responses from ADK events."""
  replies: list[str] = []
  tool_results: list[dict[str, Any]] = []
  remaining_nested = list(nested_tool_results or [])
  for ev in events:
    ev_content = getattr(ev, "content", None)
    if not ev_content:
      continue
    role = getattr(ev_content, "role", None)
    for part in ev_content.parts or []:
      fr = getattr(part, "function_response", None)
      if fr and fr.name and fr.name != "adk_request_confirmation":
        prefix = f"{fr.name}>"
        if remaining_nested:
          kept: list[dict[str, Any]] = []
          for nested in remaining_nested:
            if str(nested.get("tool", "")).startswith(prefix):
              tool_results.append(nested)
            else:
              kept.append(nested)
          remaining_nested = kept
        raw_resp = fr.response
        resp_dict = (
            dict(raw_resp)
            if isinstance(raw_resp, dict)
            else ({"value": raw_resp} if raw_resp is not None else {})
        )
        tool_results.append(
            {
                "tool": fr.name,
                "response": PiiRedactor.scrub_dict(resp_dict),
            }
        )
      text = getattr(part, "text", None)
      if role == "model" and text and not getattr(ev, "partial", False):
        if pending_confirmations and is_raw_adk_confirmation_text(text):
          continue
        replies.append(text.strip())
  if remaining_nested:
    tool_results.extend(remaining_nested)
  combined = "\n\n".join(r for r in replies if r)
  if combined:
    return (combined, tool_results)
  if pending_confirmations:
    summaries = [
        item.get("hint") or f"Approve or reject {item.get('tool_name', 'action')}"
        for item in pending_confirmations
    ]
    return ("Pending confirmation required: " + " | ".join(summaries), tool_results)
  return ("Action completed cleanly.", tool_results)


def _current_user_dep(request: Request) -> AuthenticatedUser:
  """Resolve authenticated session cookie via app state settings."""
  return require_authenticated_user(request, request.app.state.settings)


_CurrentUser = Annotated[AuthenticatedUser, Depends(_current_user_dep)]


def create_app(
    settings: Settings | None = None,
    *,
    ledger_repo: LedgerRepository | None = None,
    session_service: Any | None = None,
    memory_service: Any | None = None,
    flash_model_override: str | BaseLlm | None = None,
    pro_model_override: str | BaseLlm | None = None,
    summarizer_llm: BaseLlm | None = None,
    pdf_llm_parser: PdfLlmParser | None = None,
    oauth_http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
  """Construct configured FastAPI application for MileWise."""
  cfg = settings or get_settings()
  configure_tracing(
      enable_cloud_trace=(
          cfg.app_env == "production"
          and bool(cfg.google_cloud_project)
          and cfg.ledger_backend == "firestore"
      ),
      project_id=cfg.google_cloud_project or None,
  )

  repo = ledger_repo or _build_repo(cfg)
  ledger_service = LedgerService(repo, default_timezone=cfg.default_timezone)
  adk_app, handles = build_milewise_app(
      cfg,
      ledger_service,
      flash_model_override=flash_model_override,
      pro_model_override=pro_model_override,
      summarizer_llm=summarizer_llm,
  )
  sess_svc = session_service or build_session_service(cfg)
  mem_svc = memory_service or build_memory_service(cfg)

  @asynccontextmanager
  async def _lifespan(_: FastAPI):
    init_fn = getattr(repo, "init", None)
    if callable(init_fn):
      res = init_fn()
      if hasattr(res, "__await__"):
        await res
    try:
      yield
    finally:
      close_fn = getattr(repo, "close", None)
      if callable(close_fn):
        res = close_fn()
        if hasattr(res, "__await__"):
          await res

  api = FastAPI(title="MileWise Lease Concierge", version=APP_VERSION, lifespan=_lifespan)
  api.state.settings = cfg
  api.state.repo = repo
  api.state.ledger_service = ledger_service
  api.state.adk_app = adk_app
  api.state.handles = handles
  api.state.session_service = sess_svc
  api.state.memory_service = mem_svc

  @api.middleware("http")
  async def _security_headers_and_csrf(request: Request, call_next: Any) -> Response:
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and (
        request.url.path.startswith("/api/") or request.url.path.startswith("/auth/")
    ):
      try:
        verify_origin_or_referer(request, cfg)
      except HTTPException as exc:
        resp = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        resp.headers["Content-Security-Policy"] = CSP_HEADER
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return resp

    response: Response = await call_next(request)
    response.headers["Content-Security-Policy"] = CSP_HEADER
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response

  def _runner() -> Runner:
    return Runner(app=adk_app, session_service=sess_svc, memory_service=mem_svc)

  session_locks: dict[tuple[str, str], asyncio.Lock] = {}
  max_session_locks = 512

  def _get_session_lock(user_id: str, session_id: str) -> asyncio.Lock:
    key = (user_id, session_id)
    lock = session_locks.get(key)
    if lock is None:
      if len(session_locks) >= max_session_locks:
        unlocked = [k for k, lk in session_locks.items() if not lk.locked()]
        for stale_key in unlocked[: max(1, len(unlocked) // 2)]:
          session_locks.pop(stale_key, None)
      lock = asyncio.Lock()
      session_locks[key] = lock
    return lock

  async def _collect_bounded_events(**run_kwargs: Any) -> list[Any]:
    events: list[Any] = []
    abort_signal = asyncio.Event()

    async def _drain() -> None:
      async for ev in _runner().run_async(
          **run_kwargs,
          run_config=RunConfig(max_llm_calls=_MAX_CHAT_LLM_CALLS),
          abort_signal=abort_signal,
      ):
        events.append(ev)

    try:
      await asyncio.wait_for(_drain(), timeout=_CHAT_TURN_TIMEOUT_SECONDS)
    except TimeoutError:
      abort_signal.set()
      raise
    return events

  async def _list_session_pending(user_id: str, session_id: str) -> list[dict[str, Any]]:
    sess = await sess_svc.get_session(
        app_name=adk_app.name, user_id=user_id, session_id=session_id
    )
    if sess is None:
      return []
    events = list(getattr(sess, "events", None) or [])
    return filter_active_pending_confirmations(
        events,
        max_age_seconds=_PENDING_CONFIRMATION_MAX_AGE_SECONDS,
        max_turns=_PENDING_CONFIRMATION_MAX_TURNS,
    )

  if STATIC_DIR.exists():
    api.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
  if GUIDE_IMAGES_DIR.exists():
    api.mount("/guide-images", StaticFiles(directory=str(GUIDE_IMAGES_DIR)), name="guide-images")

  @api.get("/sw.js")
  async def serve_service_worker() -> Response:
    sw_path = STATIC_DIR / "sw.js"
    if not sw_path.exists():
      raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service worker not found.")
    return Response(
        content=sw_path.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )

  @api.get("/manifest.json")
  async def serve_manifest() -> Response:
    manifest_path = STATIC_DIR / "manifest.json"
    if not manifest_path.exists():
      raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Manifest not found.")
    return Response(
        content=manifest_path.read_text(encoding="utf-8"),
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )

  @api.get("/", response_class=HTMLResponse)
  async def serve_index(request: Request) -> HTMLResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
      return HTMLResponse(f"<h1>MileWise v{APP_VERSION}</h1>")
    is_authed = verify_session_cookie(request.cookies.get(SESSION_COOKIE_NAME, ""), cfg) is not None
    html = index_path.read_text(encoding="utf-8")
    rendered = (
        html.replace("__APP_VERSION__", APP_VERSION)
        .replace("__APP_ENV__", cfg.app_env)
        .replace("__AUTHENTICATED__", "true" if is_authed else "false")
    )
    return HTMLResponse(content=rendered, headers={"Cache-Control": "no-store"})

  @api.get("/health")
  async def health() -> dict[str, str]:
    return {"status": "ok", "version": APP_VERSION}

  @api.get("/ready")
  async def ready() -> JSONResponse:
    try:
      await repo.list_contracts("ready-probe")
    except Exception as exc:
      emit_structured_event(
          _LOGGER,
          level=logging.ERROR,
          event_type="readiness_failed",
          message=f"Readiness check failed: {PiiRedactor.scrub_exception(exc)}",
      )
      return JSONResponse(
          {"status": "not_ready", "backend": cfg.ledger_backend},
          status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
      )
    return JSONResponse({"status": "ready", "backend": cfg.ledger_backend})

  @api.get("/auth/login")
  async def auth_login(request: Request) -> Response:
    if cfg.auth_mode == "dev_local" and cfg.app_env != "production":
      user = AuthenticatedUser(
          user_id="dev_alex_driver",
          email="alex.driver@example.com",
          name="Alex Driver",
          auth_mode="dev_local",
      )
      resp: Response = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
      if "application/json" in request.headers.get("accept", ""):
        resp = JSONResponse({"status": "logged_in", "user": user.model_dump(mode="json")})
      set_session_cookie(resp, user, cfg)
      return resp

    auth_url, state, nonce = build_google_authorize_url(cfg)
    resp = RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
    resp.set_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        value=sign_oauth_state(state, nonce, cfg),
        max_age=OAUTH_STATE_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=cfg.public_base_url.startswith("https://"),
        path="/auth",
    )
    return resp

  @api.get("/auth/callback")
  async def auth_callback(request: Request, code: str = "", state: str = "") -> Response:
    if cfg.auth_mode == "dev_local" and cfg.app_env != "production":
      raise HTTPException(
          status_code=status.HTTP_400_BAD_REQUEST,
          detail="OAuth callback is inactive in dev_local mode.",
      )
    state_cookie = request.cookies.get(OAUTH_STATE_COOKIE_NAME, "")
    if not code or not verify_oauth_state(state_cookie, state, cfg):
      raise HTTPException(
          status_code=status.HTTP_400_BAD_REQUEST,
          detail="Invalid or expired OAuth state.",
      )
    user = await exchange_google_code(code=code, settings=cfg, http_client=oauth_http_client)
    resp = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    resp.delete_cookie(key=OAUTH_STATE_COOKIE_NAME, path="/auth")
    set_session_cookie(resp, user, cfg)
    return resp

  @api.post("/auth/logout")
  async def auth_logout() -> JSONResponse:
    resp = JSONResponse({"status": "logged_out"})
    clear_session_cookie(resp, cfg)
    return resp

  @api.get("/api/me")
  async def api_me(user: _CurrentUser) -> dict[str, Any]:
    return {
        "user": user.model_dump(mode="json"),
        "auth_mode": cfg.auth_mode,
        "app_env": cfg.app_env,
        "app_version": APP_VERSION,
    }

  @api.get("/api/guide")
  async def api_guide() -> dict[str, Any]:
    return {"version": APP_VERSION, "sections": _guide_sections()}

  @api.get("/api/dashboard")
  async def api_dashboard(
      user: _CurrentUser,
      contract_id: str | None = None,
      session_id: str | None = None,
  ) -> dict[str, Any]:
    contracts = await repo.list_contracts(user.user_id)
    selected = None
    if contract_id:
      selected = next((c for c in contracts if c.contract_id == contract_id), None)
      if selected is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contract not found.")
    elif contracts:
      selected = contracts[0]

    projection_data = None
    readings_data: list[dict[str, Any]] = []
    trips_data: list[dict[str, Any]] = []
    if selected is not None:
      proj = await ledger_service.calculate_projection(user.user_id, selected.contract_id)
      readings = await repo.list_readings(
          user.user_id, selected.contract_id, include_voided=True
      )
      trips = await repo.list_planned_trips(user.user_id, selected.contract_id)
      projection_data = proj.model_dump(mode="json")
      readings_data = [_serialize_model(r) for r in readings]
      trips_data = [_serialize_model(t) for t in trips]

    pending = await _list_session_pending(user.user_id, session_id) if session_id else []
    return {
        "user": user.model_dump(mode="json"),
        "contracts": [_serialize_model(c) for c in contracts],
        "contract": _serialize_model(selected) if selected is not None else None,
        "projection": projection_data,
        "readings": readings_data,
        "planned_trips": trips_data,
        "pending_confirmations": pending,
        "app_version": APP_VERSION,
        "app_env": cfg.app_env,
    }

  @api.post("/api/contracts/extract")
  async def api_extract_contract(
      file: Annotated[UploadFile, File(...)],
      user: _CurrentUser,
  ) -> JSONResponse:
    raw_bytes = await file.read()
    filename = Path(file.filename or "contract.pdf").name
    try:
      terms = await extract_contract_ephemeral(
          raw_bytes,
          filename,
          cfg,
          ledger_service,
          llm_parser=pdf_llm_parser,
          model_override=pro_model_override,
      )
    except PayloadTooLargeError as exc:
      raise HTTPException(
          status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)
      ) from exc
    except InvalidPdfError as exc:
      raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    finally:
      del raw_bytes

    emit_structured_event(
        _LOGGER,
        level=logging.INFO,
        event_type="pdf_extracted_ephemeral",
        message="Extracted lease clauses in memory and discarded PDF bytes.",
        user_id=user.user_id,
        details={"missing_count": len(terms.missing_fields), "blocked": terms.injection_blocked},
    )
    if terms.injection_blocked:
      return JSONResponse(
          status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
          content={
              "detail": "Embedded override text detected inside uploaded document.",
              "terms": terms.model_dump(mode="json"),
              "missing_fields": terms.missing_fields,
          },
      )
    if terms.missing_fields:
      return JSONResponse(
          status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
          content={
              "detail": f"Partial extraction; confirm missing fields: {', '.join(terms.missing_fields)}",
              "terms": terms.model_dump(mode="json"),
              "missing_fields": terms.missing_fields,
          },
      )
    return JSONResponse(status_code=status.HTTP_200_OK, content=terms.model_dump(mode="json"))

  @api.post("/api/contracts", status_code=status.HTTP_201_CREATED)
  async def api_create_contract(
      body: LeaseContractInput,
      user: _CurrentUser,
  ) -> dict[str, Any]:
    saved = await ledger_service.save_contract(user.user_id, body)
    contract = await repo.get_contract(user.user_id, saved.contract_id)
    return {
        "result": saved.model_dump(mode="json"),
        "contract": _serialize_model(contract) if contract else None,
    }

  @api.post("/api/readings", status_code=status.HTTP_201_CREATED)
  async def api_create_reading(
      body: ReadingCreateBody,
      user: _CurrentUser,
  ) -> JSONResponse:
    entry = OdometerEntryInput(
        contract_id=body.contract_id,
        reading_miles=body.reading_miles,
        reading_date=body.reading_date,
        note=PiiRedactor.scrub_text(body.note),
    )
    try:
      flags = await ledger_service.preview_reading_anomalies(user.user_id, entry)
      if flags and not body.confirm_anomaly:
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "status": "confirmation_required",
                "anomaly_flags": flags,
                "detail": "Reading triggered anomaly checks and requires explicit confirmation.",
            },
        )
      saved = await ledger_service.record_reading(
          user.user_id, entry, allow_anomaly=bool(flags and body.confirm_anomaly)
      )
      http_status = status.HTTP_200_OK if saved.already_existed else status.HTTP_201_CREATED
      return JSONResponse(status_code=http_status, content=saved.model_dump(mode="json"))
    except NotFoundError as exc:
      raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValidationDomainError as exc:
      raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

  @api.post("/api/readings/extract-photo")
  async def api_extract_odometer_photo(
      file: Annotated[UploadFile, File(...)],
      user: _CurrentUser,
  ) -> JSONResponse:
    raw_bytes = await file.read()
    try:
      extracted = await extract_odometer_photo_ephemeral(
          raw_bytes,
          cfg,
          model_override=pro_model_override,
      )
    except PayloadTooLargeError as exc:
      raise HTTPException(
          status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)
      ) from exc
    except InvalidImageError as exc:
      raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
      emit_structured_event(
          _LOGGER,
          level=logging.WARNING,
          event_type="odometer_photo_extract_failed",
          message=f"Ephemeral odometer photo scan failed: {PiiRedactor.scrub_exception(exc)}",
          user_id=user.user_id,
      )
      return JSONResponse(
          status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
          content={"detail": "Could not read odometer mileage from image; enter miles manually."},
      )
    finally:
      del raw_bytes

    emit_structured_event(
        _LOGGER,
        level=logging.INFO,
        event_type="odometer_photo_extracted_ephemeral",
        message="Scanned odometer dashboard photo in memory and discarded bytes.",
        user_id=user.user_id,
        details={"confidence": extracted.confidence, "unit": extracted.unit},
    )
    return JSONResponse(status_code=status.HTTP_200_OK, content=extracted.model_dump(mode="json"))

  @api.post("/api/readings/{reading_id}/void")
  async def api_void_reading(
      reading_id: str,
      body: VoidBody,
      user: _CurrentUser,
  ) -> dict[str, Any]:
    from datetime import date

    try:
      corr_date = date.fromisoformat(body.corrected_date) if body.corrected_date else None
      result = await ledger_service.void_or_correct_reading(
          user.user_id,
          VoidCorrectionInput(
              contract_id=body.contract_id,
              target_reading_id=reading_id,
              reason=PiiRedactor.scrub_text(body.reason),
              corrected_miles=body.corrected_miles,
              corrected_date=corr_date,
          ),
      )
      return result.model_dump(mode="json")
    except NotFoundError as exc:
      raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ValidationDomainError, ConflictError, ValueError) as exc:
      raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

  @api.post("/api/trips", status_code=status.HTTP_201_CREATED)
  async def api_create_trip(
      body: PlannedTripInput,
      user: _CurrentUser,
  ) -> dict[str, Any]:
    try:
      saved = await ledger_service.add_planned_trip(user.user_id, body)
      return saved.model_dump(mode="json")
    except NotFoundError as exc:
      raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValidationDomainError as exc:
      raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

  @api.post("/api/chat")
  async def api_chat(
      body: ChatRequestBody,
      user: _CurrentUser,
  ) -> JSONResponse:
    # Memory-block delimiters are reserved for server-injected context only.
    user_message = strip_memory_tags(body.message).strip()
    if not user_message:
      raise HTTPException(
          status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
          detail="Message is empty after removing reserved markup.",
      )

    contracts = await repo.list_contracts(user.user_id)
    effective_cid = body.contract_id
    if not effective_cid and len(contracts) == 1:
      effective_cid = contracts[0].contract_id

    session = None
    if body.session_id:
      session = await sess_svc.get_session(
          app_name=adk_app.name, user_id=user.user_id, session_id=body.session_id
      )
    if session is None:
      initial_state = {"active_contract_id": effective_cid} if effective_cid else {}
      session = await sess_svc.create_session(
          app_name=adk_app.name, user_id=user.user_id, state=initial_state
      )

    prompt_text = user_message
    if effective_cid:
      prompt_text = f"[active_contract_id={effective_cid}]\n{user_message}"
    elif len(contracts) > 1:
      contract_summary = ", ".join(
          f"{c.contract_id} ({c.vehicle_name})" for c in contracts[:10]
      )
      prompt_text = f"[available_contracts={contract_summary}]\n{user_message}"

    trace_id = uuid4().hex[:12]
    async with _get_session_lock(user.user_id, session.id):
      events: list[Any] = []
      for attempt in range(2):
        existing_pending = await _list_session_pending(user.user_id, session.id)
        pending_keys = [
            make_confirmation_key(item.get("tool_name", ""), item.get("args"))
            for item in existing_pending
        ]
        state_delta: dict[str, Any] = {"milewise:pending_gate_keys": pending_keys}
        if effective_cid:
          state_delta["active_contract_id"] = effective_cid
        try:
          events = await _collect_bounded_events(
              user_id=user.user_id,
              session_id=session.id,
              new_message=types.Content(role="user", parts=[types.Part(text=prompt_text)]),
              state_delta=state_delta,
          )
          break
        except StaleSessionError:
          if attempt == 0:
            emit_structured_event(
                _LOGGER,
                level=logging.WARNING,
                event_type="chat_stale_session_retry",
                message="Stale session timestamp detected; reloading session for one retry.",
                user_id=user.user_id,
                session_id=session.id,
                details={"trace_id": trace_id},
            )
            refreshed = await sess_svc.get_session(
                app_name=adk_app.name, user_id=user.user_id, session_id=session.id
            )
            if refreshed is not None:
              session = refreshed
            continue
          emit_structured_event(
              _LOGGER,
              level=logging.WARNING,
              event_type="chat_stale_session_conflict",
              message="Concurrent chat session conflict persisted after retry.",
              user_id=user.user_id,
              session_id=session.id,
              details={"trace_id": trace_id},
          )
          return JSONResponse(
              status_code=status.HTTP_409_CONFLICT,
              content={
                  "detail": "Another request for this conversation is in progress; please retry.",
                  "trace_id": trace_id,
              },
          )
        except (TimeoutError, LlmCallsLimitExceededError) as exc:
          emit_structured_event(
              _LOGGER,
              level=logging.WARNING,
              event_type="chat_turn_budget_exceeded",
              message=f"Chat turn stopped ({type(exc).__name__}).",
              user_id=user.user_id,
              session_id=session.id,
              details={"trace_id": trace_id},
          )
          return JSONResponse(
              status_code=status.HTTP_504_GATEWAY_TIMEOUT,
              content={
                  "detail": "Concierge timed out or exceeded step limit. Please ask a narrower question.",
                  "trace_id": trace_id,
              },
          )
        except Exception as exc:
          emit_structured_event(
              _LOGGER,
              level=logging.ERROR,
              event_type="chat_turn_failed",
              message=f"Unhandled concierge error: {PiiRedactor.scrub_exception(exc)}",
              user_id=user.user_id,
              session_id=session.id,
              details={"trace_id": trace_id},
          )
          return JSONResponse(
              status_code=status.HTTP_502_BAD_GATEWAY,
              content={
                  "detail": f"Concierge encountered a temporary error (ref: {trace_id}). Please retry.",
                  "trace_id": trace_id,
              },
          )

      pending = await _list_session_pending(user.user_id, session.id)
      pending_by_id = {item["approval_id"]: item for item in pending}
      turn_pending = [
          pending_by_id[item["approval_id"]]
          for item in extract_pending_confirmations(events)
          if item["approval_id"] in pending_by_id
      ]
      inv_ids = list(
          dict.fromkeys(
              inv for inv in (getattr(ev, "invocation_id", "") for ev in events) if inv
          )
      )
      nested_tools = handles.observability_plugin.pop_nested_tool_results(inv_ids)
      reply, tool_results = _extract_reply_and_tools(
          events,
          pending_confirmations=turn_pending,
          nested_tool_results=nested_tools,
      )
      return JSONResponse(
          status_code=status.HTTP_200_OK,
          content={
              "session_id": session.id,
              "reply": PiiRedactor.scrub_text(reply),
              "pending_confirmations": pending,
              "tool_results": tool_results,
          },
      )

  @api.post("/api/hitl/resume")
  async def api_hitl_resume(
      body: HitlResumeBody,
      user: _CurrentUser,
  ) -> JSONResponse:
    trace_id = uuid4().hex[:12]
    async with _get_session_lock(user.user_id, body.session_id):
      session = await sess_svc.get_session(
          app_name=adk_app.name, user_id=user.user_id, session_id=body.session_id
      )
      if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")

      pending = await _list_session_pending(user.user_id, body.session_id)
      match = next(
          (
              item
              for item in pending
              if body.function_call_id
              in {item["approval_id"], item["original_function_call_id"]}
          ),
          None,
      )
      if match is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Confirmation request has expired or was already resolved.",
        )

      if body.confirmed and body.modified_args:
        orig_args = match.get("args") or {}
        if any(orig_args.get(k) != v for k, v in body.modified_args.items()):
          raise HTTPException(
              status_code=status.HTTP_409_CONFLICT,
              detail="Paused tool arguments are immutable; reject and submit updated values.",
          )

      inv_id = body.invocation_id or match["invocation_id"]
      events: list[Any] = []
      for attempt in range(2):
        try:
          events = await _collect_bounded_events(
              user_id=user.user_id,
              session_id=body.session_id,
              invocation_id=inv_id,
              new_message=build_confirmation_response_content(match["approval_id"], body.confirmed),
          )
          break
        except StaleSessionError as err:
          if attempt == 0:
            emit_structured_event(
                _LOGGER,
                level=logging.WARNING,
                event_type="hitl_stale_session_retry",
                message="Stale session timestamp detected during HITL resume; reloading pending state.",
                user_id=user.user_id,
                session_id=body.session_id,
                details={"trace_id": trace_id},
            )
            pending = await _list_session_pending(user.user_id, body.session_id)
            refreshed_match = next(
                (
                    item
                    for item in pending
                    if body.function_call_id
                    in {item["approval_id"], item["original_function_call_id"]}
                ),
                None,
            )
            if refreshed_match is None:
              raise HTTPException(
                  status_code=status.HTTP_409_CONFLICT,
                  detail="Confirmation request has expired or was already resolved.",
              ) from err
            match = refreshed_match
            inv_id = body.invocation_id or match["invocation_id"]
            continue
          emit_structured_event(
              _LOGGER,
              level=logging.WARNING,
              event_type="hitl_stale_session_conflict",
              message="Concurrent HITL session conflict persisted after retry.",
              user_id=user.user_id,
              session_id=body.session_id,
              details={"trace_id": trace_id},
          )
          return JSONResponse(
              status_code=status.HTTP_409_CONFLICT,
              content={
                  "ok": False,
                  "detail": "Another request for this conversation is in progress; please retry.",
                  "trace_id": trace_id,
              },
          )
        except (TimeoutError, LlmCallsLimitExceededError) as exc:
          emit_structured_event(
              _LOGGER,
              level=logging.WARNING,
              event_type="hitl_resume_budget_exceeded",
              message=f"HITL resume stopped ({type(exc).__name__}).",
              user_id=user.user_id,
              session_id=body.session_id,
              details={"trace_id": trace_id},
          )
          return JSONResponse(
              status_code=status.HTTP_504_GATEWAY_TIMEOUT,
              content={
                  "ok": False,
                  "detail": "Confirmation resume timed out or exceeded step limit.",
                  "trace_id": trace_id,
              },
          )
        except Exception as exc:
          emit_structured_event(
              _LOGGER,
              level=logging.ERROR,
              event_type="hitl_resume_failed",
              message=f"Unhandled HITL resume error: {PiiRedactor.scrub_exception(exc)}",
              user_id=user.user_id,
              session_id=body.session_id,
              details={"trace_id": trace_id},
          )
          return JSONResponse(
              status_code=status.HTTP_502_BAD_GATEWAY,
              content={
                  "ok": False,
                  "detail": f"Could not complete confirmation (ref: {trace_id}).",
                  "trace_id": trace_id,
              },
          )

      remaining = await _list_session_pending(user.user_id, body.session_id)
      remaining_by_id = {item["approval_id"]: item for item in remaining}
      turn_remaining = [
          remaining_by_id[item["approval_id"]]
          for item in extract_pending_confirmations(events)
          if item["approval_id"] in remaining_by_id
      ]
      inv_ids = list(
          dict.fromkeys(
              inv for inv in (getattr(ev, "invocation_id", "") for ev in events) if inv
          )
      )
      nested_tools = handles.observability_plugin.pop_nested_tool_results(inv_ids)
      reply, tool_results = _extract_reply_and_tools(
          events,
          pending_confirmations=turn_remaining,
          nested_tool_results=nested_tools,
      )
      tool_errors: list[str] = []
      for tr in tool_results:
        resp_obj = tr.get("response") or {}
        st_val = str(resp_obj.get("status", "")).lower()
        if st_val == "error" or (body.confirmed and st_val == "rejected"):
          tool_errors.append(
              str(resp_obj.get("error") or resp_obj.get("detail") or f"Tool {tr.get('tool')} failed.")
          )

      ok = len(tool_errors) == 0
      return JSONResponse(
          status_code=status.HTTP_200_OK,
          content={
              "ok": ok,
              "error": PiiRedactor.scrub_text(tool_errors[0]) if tool_errors else None,
              "session_id": body.session_id,
              "confirmed": body.confirmed,
              "reply": PiiRedactor.scrub_text(reply),
              "pending_confirmations": remaining,
              "tool_results": tool_results,
          },
      )

  return api


app = create_app()
