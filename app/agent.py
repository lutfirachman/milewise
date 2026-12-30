"""ADK 2.17.1 multi-agent App builder, session/memory factories, and ephemeral PDF runner."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from google.adk.agents import LlmAgent
from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.memory import (
    BaseMemoryService,
    InMemoryMemoryService,
    VertexAiMemoryBankService,
)
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import (
    BaseSessionService,
    DatabaseSessionService,
    InMemorySessionService,
    VertexAiSessionService,
)
from google.adk.tools import AgentTool
from google.genai import types
from pydantic import BaseModel, Field, ValidationError

from app.config import Settings
from app.models.schemas import ExtractedLeaseTerms, ExtractedOdometerPhoto
from app.observability.logging import configure_json_logging, emit_structured_event
from app.observability.tracing import enforce_no_content_capture_env
from app.plugins import (
    MileWiseMemoryPlugin,
    MileWiseObservabilityPlugin,
    MileWisePolicyPlugin,
    SafePreloadMemoryTool,
)
from app.plugins.policy_plugin import make_confirmation_key
from app.prompts import (
    build_extractor_instruction,
    build_photo_extractor_instruction,
    make_concierge_instruction_provider,
    make_extractor_instruction_provider,
    make_strategist_instruction_provider,
)
from app.security.image_validator import validate_image_bytes
from app.security.pdf_validator import validate_pdf_bytes
from app.security.pii_redactor import PiiRedactor
from app.storage.service import LedgerService
from app.tools import LeaseToolsetBundle, build_lease_tools

_LOGGER = configure_json_logging(logger_name="milewise.agent")

PdfLlmParser = Callable[[bytes, str], Awaitable[ExtractedLeaseTerms]]


class MultimodalPdfExtraction(BaseModel):
  """Flat schema emitted by the ephemeral multimodal PDF model before deterministic normalization."""

  vehicle_name: str | None = None
  start_date: str | None = None
  end_date: str | None = None
  duration_months: int | None = None
  annual_miles_allowed: int | None = None
  additional_annual_miles_purchased: int | None = None
  total_miles_allowed: int | None = None
  excess_mile_rate_usd: float | None = None
  excess_mile_rate_cents: float | None = None
  start_odometer: int | None = None
  residual_value_usd: float | None = None
  disposition_fee_usd: float | None = None
  purchase_option_fee_usd: float | None = None
  notes: str = Field(default="")


class OdometerPhotoExtraction(BaseModel):
  """Structured schema emitted by ephemeral odometer dashboard photo vision runner."""

  reading_miles: int | None = None
  raw_value: int | None = None
  unit: Literal["miles", "km", "unknown"] = "unknown"
  confidence: Literal["high", "medium", "low"] = "low"
  notes: str = Field(default="")


@dataclass(frozen=True, slots=True)
class MileWiseRuntimeHandles:
  """Handles exposing the compiled ADK App, agents, plugins, and toolset."""

  app: App
  root_agent: LlmAgent
  contract_extractor: LlmAgent
  financial_strategist: LlmAgent
  policy_plugin: MileWisePolicyPlugin
  observability_plugin: MileWiseObservabilityPlugin
  memory_plugin: MileWiseMemoryPlugin
  toolset: LeaseToolsetBundle
  preload_memory_tool: SafePreloadMemoryTool | None = None


def build_milewise_app(
    settings: Settings,
    ledger_service: LedgerService,
    *,
    flash_model_override: str | BaseLlm | None = None,
    pro_model_override: str | BaseLlm | None = None,
    summarizer_llm: BaseLlm | None = None,
    default_user_id: str = "dev-user",
) -> tuple[App, MileWiseRuntimeHandles]:
  """Construct chat-mode ADK 2.17.1 App with two read-only Pro sub-agents and 3 plugins."""
  enforce_no_content_capture_env()

  flash_model: str | BaseLlm = flash_model_override or settings.flash_model
  pro_model: str | BaseLlm = pro_model_override or settings.pro_model

  toolset = build_lease_tools(ledger_service, default_user_id=default_user_id)
  extract_tool = next(
      t for t in toolset.adk_tools if t.name == "extract_lease_contract_terms"
  )

  contract_extractor = LlmAgent(
      name="contract_extractor",
      description="Read-only lease clause parser for uploaded PDFs or pasted lease agreements.",
      model=pro_model,
      mode="task",
      disallow_transfer_to_parent=True,
      disallow_transfer_to_peers=True,
      instruction=make_extractor_instruction_provider(settings.default_timezone),
      tools=[extract_tool],
  )

  financial_strategist = LlmAgent(
      name="financial_strategist",
      description="Read-only lease financial strategist for turn-in, pre-buy, buyout, and trip trade-offs.",
      model=pro_model,
      mode="task",
      disallow_transfer_to_parent=True,
      disallow_transfer_to_peers=True,
      instruction=make_strategist_instruction_provider(settings.default_timezone),
      tools=list(toolset.read_only_tools),
  )

  extractor_tool = AgentTool(agent=contract_extractor, include_plugins=True)
  strategist_tool = AgentTool(agent=financial_strategist, include_plugins=True)
  preload_memory_tool = SafePreloadMemoryTool()

  root_agent = LlmAgent(
      name="milewise_concierge",
      model=flash_model,
      include_contents="default",
      instruction=make_concierge_instruction_provider(settings.default_timezone),
      tools=[*toolset.adk_tools, extractor_tool, strategist_tool, preload_memory_tool],
      sub_agents=[],
  )

  policy_plugin = MileWisePolicyPlugin()
  observability_plugin = MileWiseObservabilityPlugin()
  memory_plugin = MileWiseMemoryPlugin()

  compaction_cfg = EventsCompactionConfig(
      compaction_interval=5,
      overlap_size=1,
      summarizer=LlmEventSummarizer(llm=summarizer_llm) if summarizer_llm is not None else None,
  )

  adk_app = App(
      name="milewise",
      root_agent=root_agent,
      resumability_config=ResumabilityConfig(is_resumable=True),
      events_compaction_config=compaction_cfg,
      plugins=[policy_plugin, observability_plugin, memory_plugin],
  )

  handles = MileWiseRuntimeHandles(
      app=adk_app,
      root_agent=root_agent,
      contract_extractor=contract_extractor,
      financial_strategist=financial_strategist,
      policy_plugin=policy_plugin,
      observability_plugin=observability_plugin,
      memory_plugin=memory_plugin,
      toolset=toolset,
      preload_memory_tool=preload_memory_tool,
  )
  return adk_app, handles


def build_session_service(settings: Settings) -> BaseSessionService:
  """Build configured ADK SessionService (SQLite locally, Vertex AI Agent Engine on GCP)."""
  if settings.session_backend == "vertex":
    return VertexAiSessionService(
        project=settings.google_cloud_project,
        location=settings.google_cloud_agent_engine_location,
        agent_engine_id=settings.agent_engine_id,
    )
  if ":///" in settings.session_db_url:
    raw_path = settings.session_db_url.split(":///", 1)[1].split("?", 1)[0]
    if raw_path and raw_path != ":memory:":
      Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
  return DatabaseSessionService(db_url=settings.session_db_url)


def build_memory_service(settings: Settings) -> BaseMemoryService:
  """Build configured ADK MemoryService (InMemory locally, Memory Bank on GCP)."""
  if settings.memory_backend == "vertex":
    return VertexAiMemoryBankService(
        project=settings.google_cloud_project,
        location=settings.google_cloud_agent_engine_location,
        agent_engine_id=settings.agent_engine_id,
    )
  return InMemoryMemoryService()


def _parse_flexible_date(raw_value: str | None) -> date | None:
  """Parse ISO, slash, or written English dates cleanly."""
  if not raw_value:
    return None
  cleaned = re.sub(r"\s+", " ", raw_value.strip())
  for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%Y/%m/%d", "%B %d, %Y", "%b %d, %Y"):
    try:
      return datetime.strptime(cleaned, fmt).date()
    except ValueError:
      continue
  return None


def _strip_json_fences(raw_text: str) -> str:
  """Remove optional Markdown JSON code fences around structured model responses."""
  stripped = raw_text.strip()
  fence_match = re.match(r"^```(?:json)?\s*\n(.*?)\n```$", stripped, re.DOTALL | re.IGNORECASE)
  return fence_match.group(1).strip() if fence_match else stripped


def parse_multimodal_pdf_json(raw_output: str) -> MultimodalPdfExtraction:
  """Validate structured JSON text produced by the ephemeral multimodal PDF runner."""
  cleaned = _strip_json_fences(raw_output)
  return MultimodalPdfExtraction.model_validate_json(cleaned)


def normalize_multimodal_extraction(
    raw: MultimodalPdfExtraction,
    fallback: ExtractedLeaseTerms,
    filename: str,
) -> ExtractedLeaseTerms:
  """Normalize multimodal PDF extraction deterministically against fallback regex clauses."""
  vehicle_name = (
      PiiRedactor.scrub_text(raw.vehicle_name.strip())
      if raw.vehicle_name and raw.vehicle_name.strip()
      else fallback.vehicle_name
  )
  start_date = _parse_flexible_date(raw.start_date) or fallback.start_date
  end_date = _parse_flexible_date(raw.end_date) or fallback.end_date

  duration_months = (
      raw.duration_months
      if raw.duration_months is not None and 1 <= raw.duration_months <= 84
      else fallback.duration_months
  )
  if duration_months is None and start_date is not None and end_date is not None and end_date > start_date:
    duration_months = max(1, min(84, round((end_date - start_date).days / 30.4375)))

  raw_total = (
      raw.total_miles_allowed
      if raw.total_miles_allowed is not None and raw.total_miles_allowed > 0
      else None
  )
  annual = (
      raw.annual_miles_allowed
      if raw.annual_miles_allowed is not None and raw.annual_miles_allowed > 0
      else None
  )
  extra_annual = (
      raw.additional_annual_miles_purchased
      if raw.additional_annual_miles_purchased is not None and raw.additional_annual_miles_purchased > 0
      else 0
  )
  base_prorated = round(annual * duration_months / 12) if (annual and duration_months) else None
  if (
      annual is not None
      and duration_months is not None
      and (
          raw_total is None
          or (duration_months != 12 and raw_total == annual)
          or (extra_annual > 0 and raw_total == base_prorated)
      )
  ):
    total_miles_allowed: int | None = round((annual + extra_annual) * duration_months / 12)
  elif raw_total is not None:
    total_miles_allowed = raw_total
  else:
    total_miles_allowed = fallback.total_miles_allowed

  excess_rate = raw.excess_mile_rate_usd
  if excess_rate is None and raw.excess_mile_rate_cents is not None:
    excess_rate = round(raw.excess_mile_rate_cents / 100.0, 4)
  if excess_rate is not None and (excess_rate < 0 or excess_rate > 10.0):
    excess_rate = None
  if excess_rate is None:
    excess_rate = fallback.excess_mile_rate_usd

  start_odometer = (
      raw.start_odometer
      if raw.start_odometer is not None and raw.start_odometer >= 0
      else fallback.start_odometer
  )
  residual_value_usd = (
      raw.residual_value_usd
      if raw.residual_value_usd is not None and raw.residual_value_usd >= 0
      else fallback.residual_value_usd
  )
  disposition_fee_usd = (
      raw.disposition_fee_usd
      if raw.disposition_fee_usd is not None and raw.disposition_fee_usd >= 0
      else fallback.disposition_fee_usd
  )
  purchase_option_fee_usd = (
      raw.purchase_option_fee_usd
      if raw.purchase_option_fee_usd is not None and raw.purchase_option_fee_usd >= 0
      else fallback.purchase_option_fee_usd
  )

  required_map: dict[str, Any] = {
      "vehicle_name": vehicle_name,
      "start_date": start_date,
      "end_date": end_date,
      "duration_months": duration_months,
      "total_miles_allowed": total_miles_allowed,
      "excess_mile_rate_usd": excess_rate,
  }
  missing = [key for key, value in required_map.items() if value is None]

  raw_notes = PiiRedactor.scrub_text(raw.notes.strip()) if raw.notes else ""
  notes = raw_notes or f"Parsed ephemerally via multimodal Gemini from {filename}; PDF bytes discarded."
  return ExtractedLeaseTerms(
      vehicle_name=vehicle_name,
      start_date=start_date,
      end_date=end_date,
      duration_months=duration_months,
      total_miles_allowed=total_miles_allowed,
      excess_mile_rate_usd=excess_rate,
      start_odometer=start_odometer,
      residual_value_usd=residual_value_usd,
      disposition_fee_usd=disposition_fee_usd,
      purchase_option_fee_usd=purchase_option_fee_usd,
      missing_fields=missing,
      injection_blocked=fallback.injection_blocked,
      notes=notes,
  )


async def extract_contract_ephemeral(
    pdf_bytes: bytes,
    filename: str,
    settings: Settings,
    ledger_service: LedgerService,
    *,
    llm_parser: PdfLlmParser | None = None,
    model_override: str | BaseLlm | None = None,
) -> ExtractedLeaseTerms:
  """Validate and extract lease clauses in memory without persisting PDF bytes to storage/sessions."""
  validated = validate_pdf_bytes(
      pdf_bytes,
      max_bytes=settings.pdf_max_bytes,
      max_pages=settings.pdf_max_pages,
  )

  bundle = build_lease_tools(ledger_service)
  raw_dict = bundle.raw_functions["extract_lease_contract_terms"](
      validated.extracted_text, filename
  )
  regex_terms = ExtractedLeaseTerms.model_validate(raw_dict)

  if regex_terms.injection_blocked:
    return regex_terms

  if llm_parser is not None:
    return await llm_parser(pdf_bytes, filename)

  if not regex_terms.missing_fields:
    return regex_terms

  if bool(settings.google_cloud_project) or model_override is not None:
    try:
      raw_output = await run_ephemeral_pdf_runner(
          pdf_bytes,
          filename,
          settings,
          model=model_override or settings.pro_model,
      )
      parsed = parse_multimodal_pdf_json(raw_output)
      return normalize_multimodal_extraction(parsed, regex_terms, filename)
    except (ValidationError, ValueError, RuntimeError, OSError) as exc:
      emit_structured_event(
          _LOGGER,
          level=logging.WARNING,
          event_type="pdf_multimodal_fallback_failed",
          message=f"Multimodal PDF extraction fallback failed: {PiiRedactor.scrub_exception(exc)}",
      )
      return regex_terms

  return regex_terms


async def run_ephemeral_pdf_runner(
    pdf_bytes: bytes,
    filename: str,
    settings: Settings,
    *,
    model: str | BaseLlm | None = None,
) -> str:
  """Run a throwaway single-turn multimodal PDF Runner that never saves session events to DB."""
  extractor = LlmAgent(
      name="ephemeral_pdf_extractor",
      model=model or settings.pro_model,
      instruction=build_extractor_instruction(settings.default_timezone),
      output_schema=MultimodalPdfExtraction,
  )
  ephemeral_sessions = InMemorySessionService()
  session = await ephemeral_sessions.create_session(app_name="milewise_pdf", user_id="ephemeral")
  runner = Runner(app_name="milewise_pdf", agent=extractor, session_service=ephemeral_sessions)
  content = types.Content(
      role="user",
      parts=[
          types.Part.from_text(
              text=f"Extract lease contract clauses from the attached PDF '{filename}'."
          ),
          types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
      ],
  )
  outputs: list[str] = []
  async for ev in runner.run_async(user_id="ephemeral", session_id=session.id, new_message=content):
    if getattr(ev, "partial", False):
      continue
    ev_content = getattr(ev, "content", None)
    if not ev_content or getattr(ev_content, "role", None) != "model":
      continue
    for part in ev_content.parts or []:
      if getattr(part, "text", None):
        outputs.append(part.text)
  return "\n".join(outputs)


def normalize_odometer_photo_extraction(raw: OdometerPhotoExtraction) -> ExtractedOdometerPhoto:
  """Normalize ephemeral odometer photo output, converting km to miles when labeled."""
  warning = ""
  converted = False
  miles = raw.reading_miles
  raw_val = raw.raw_value if raw.raw_value is not None else raw.reading_miles

  if raw.unit == "km" and raw_val is not None:
    miles = round(raw_val * 0.621371)
    converted = True
    warning = f"Detected kilometers ({raw_val:,} km); converted to {miles:,} mi. Verify unit before saving."
  elif raw.confidence == "low" or miles is None:
    warning = "Low-confidence reading from photo; verify dashboard mileage manually before saving."
  elif raw.unit == "unknown":
    warning = "Odometer unit (miles vs. km) unclear in photo; verify displayed unit before saving."

  if miles is not None and not (0 <= miles <= 999_999):
    miles = None
    warning = "Extracted mileage outside valid range (0-999,999); verify manually."

  clean_notes = PiiRedactor.scrub_text(raw.notes.strip()) if raw.notes else ""
  return ExtractedOdometerPhoto(
      reading_miles=miles,
      raw_value=raw_val,
      unit=raw.unit,
      confidence=raw.confidence,
      converted_from_km=converted,
      warning=warning,
      notes=clean_notes or "Parsed ephemerally from camera photo; image bytes discarded.",
  )


async def run_ephemeral_odometer_photo_runner(
    image_bytes: bytes,
    mime_type: str,
    settings: Settings,
    *,
    model: str | BaseLlm | None = None,
) -> str:
  """Run a throwaway vision Runner on an odometer image without saving to session storage."""
  extractor = LlmAgent(
      name="ephemeral_odometer_photo_extractor",
      model=model or settings.pro_model,
      instruction=build_photo_extractor_instruction(settings.default_timezone),
      output_schema=OdometerPhotoExtraction,
  )
  ephemeral_sessions = InMemorySessionService()
  session = await ephemeral_sessions.create_session(app_name="milewise_photo", user_id="ephemeral")
  runner = Runner(app_name="milewise_photo", agent=extractor, session_service=ephemeral_sessions)
  content = types.Content(
      role="user",
      parts=[
          types.Part.from_text(
              text="Extract only the total vehicle odometer reading and unit (miles vs. km) from this dashboard photo."
          ),
          types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
      ],
  )
  outputs: list[str] = []
  async for ev in runner.run_async(user_id="ephemeral", session_id=session.id, new_message=content):
    if getattr(ev, "partial", False):
      continue
    ev_content = getattr(ev, "content", None)
    if not ev_content or getattr(ev_content, "role", None) != "model":
      continue
    for part in ev_content.parts or []:
      if getattr(part, "text", None):
        outputs.append(part.text)
  return "\n".join(outputs)


async def extract_odometer_photo_ephemeral(
    image_bytes: bytes,
    settings: Settings,
    *,
    model_override: str | BaseLlm | None = None,
) -> ExtractedOdometerPhoto:
  """Validate image magic bytes and extract odometer mileage in memory without persistence."""
  validated = validate_image_bytes(image_bytes)
  if not (bool(settings.google_cloud_project) or model_override is not None):
    return ExtractedOdometerPhoto(
        warning="Multimodal vision backend not configured; enter odometer reading manually.",
        notes="Image bytes validated and discarded without persistence.",
    )
  raw_output = await run_ephemeral_odometer_photo_runner(
      image_bytes,
      validated.mime_type,
      settings,
      model=model_override or settings.pro_model,
  )
  parsed = OdometerPhotoExtraction.model_validate_json(_strip_json_fences(raw_output))
  return normalize_odometer_photo_extraction(parsed)


def is_raw_adk_confirmation_text(text: str) -> bool:
  """Return True when text contains raw ADK internal confirmation instructions."""
  lowered = text.lower()
  return "functionresponse" in lowered or "toolconfirmation" in lowered


def _as_optional_int(value: Any) -> int | None:
  if value is None or isinstance(value, bool):
    return None
  try:
    return int(value)
  except (TypeError, ValueError):
    return None


def _as_optional_float(value: Any) -> float | None:
  if value is None or isinstance(value, bool):
    return None
  try:
    return float(value)
  except (TypeError, ValueError):
    return None


def format_confirmation_hint(
    tool_name: str,
    args: dict[str, Any],
    raw_hint: str = "",
) -> str:
  """Format a concise, ASCII-only human confirmation summary from tool arguments."""
  cleaned_raw = raw_hint.strip()
  if cleaned_raw and not is_raw_adk_confirmation_text(cleaned_raw):
    return PiiRedactor.scrub_text(cleaned_raw)

  if tool_name == "save_lease_contract":
    vehicle = str(args.get("vehicle_name") or "lease contract").strip()
    start_date = str(args.get("start_date") or "").strip()
    end_date = str(args.get("end_date") or "").strip()
    miles_val = _as_optional_int(args.get("total_miles_allowed"))
    rate_val = _as_optional_float(args.get("excess_mile_rate_usd"))
    details: list[str] = []
    if start_date and end_date:
      details.append(f"{start_date} to {end_date}")
    if miles_val is not None:
      details.append(f"{miles_val:,} mi")
    if rate_val is not None:
      details.append(f"${rate_val:.2f}/mi")
    suffix = f" ({', '.join(details)})" if details else ""
    hint_text = f"Confirm saving lease: {vehicle}{suffix}"
  elif tool_name == "add_planned_trip":
    title = str(args.get("title") or "planned trip").strip()
    trip_miles = _as_optional_int(args.get("trip_miles"))
    planned_date = str(args.get("planned_date") or "").strip()
    parts: list[str] = []
    if trip_miles is not None:
      parts.append(f"{trip_miles:,} mi")
    if planned_date:
      parts.append(f"on {planned_date}")
    suffix = f" ({' '.join(parts)})" if parts else ""
    hint_text = f"Confirm adding planned trip: {title}{suffix}"
  elif tool_name == "void_or_correct_odometer_reading":
    target_id = str(args.get("target_reading_id") or "reading").strip()
    reason = str(args.get("reason") or "user correction").strip()
    corr_miles = _as_optional_int(args.get("corrected_miles"))
    corr_part = f", corrected to {corr_miles:,} mi" if corr_miles is not None else ""
    hint_text = f"Confirm voiding odometer reading {target_id} (reason: {reason}{corr_part})"
  elif tool_name == "record_odometer_reading":
    miles_val = _as_optional_int(args.get("reading_miles"))
    reading_date = str(args.get("reading_date") or "").strip()
    parts = []
    if miles_val is not None:
      parts.append(f"{miles_val:,} mi")
    if reading_date:
      parts.append(f"on {reading_date}")
    detail = " ".join(parts) if parts else "checkpoint"
    hint_text = f"Confirm odometer reading: {detail}"
  else:
    hint_text = f"Confirm executing {tool_name or 'action'}"

  return PiiRedactor.scrub_text(hint_text)


PENDING_CONFIRMATION_MAX_AGE_SECONDS = 86_400.0
PENDING_CONFIRMATION_MAX_TURNS = 10


def _is_ordinary_user_turn(ev: Any) -> bool:
  """Return True when an event represents a user chat message (not a confirmation resume)."""
  ev_content = getattr(ev, "content", None)
  if not ev_content or getattr(ev_content, "role", None) != "user":
    return False
  parts = list(getattr(ev_content, "parts", None) or [])
  if any(
      getattr(getattr(p, "function_response", None), "name", None)
      == "adk_request_confirmation"
      for p in parts
  ):
    return False
  return any(bool(str(getattr(p, "text", "") or "").strip()) for p in parts)


def extract_pending_confirmations(events: list[Any]) -> list[dict[str, Any]]:
  """Extract structured confirmation requests strictly from stored session/event payloads."""
  pending: list[dict[str, Any]] = []
  for ev in events:
    ev_content = getattr(ev, "content", None)
    if not ev_content or not getattr(ev_content, "parts", None):
      continue
    actions = getattr(ev, "actions", None)
    confirm_map = getattr(actions, "requested_tool_confirmations", None) or {}
    for part in ev_content.parts:
      fc = getattr(part, "function_call", None)
      if not fc or fc.name != "adk_request_confirmation" or not fc.id:
        continue
      args = dict(fc.args or {})
      orig_fc = args.get("originalFunctionCall") or {}
      orig_id = orig_fc.get("id", "")
      tc_raw = args.get("toolConfirmation")
      tc_dict = dict(tc_raw) if isinstance(tc_raw, dict) else {}
      tool_conf = confirm_map.get(orig_id)
      payload = tc_dict.get("payload") or getattr(tool_conf, "payload", None) or {}
      raw_hint = tc_dict.get("hint") or getattr(tool_conf, "hint", "") or ""
      tool_name = str(orig_fc.get("name", ""))
      scrubbed_args = PiiRedactor.scrub_dict(dict(orig_fc.get("args") or {}))
      pending.append(
          {
              "approval_id": fc.id,
              "invocation_id": ev.invocation_id,
              "original_function_call_id": orig_id,
              "tool_name": tool_name,
              "args": scrubbed_args,
              "hint": format_confirmation_hint(tool_name, scrubbed_args, str(raw_hint)),
              "payload": PiiRedactor.scrub_dict(dict(payload) if isinstance(payload, dict) else {}),
          }
      )
  return pending


def filter_active_pending_confirmations(
    events: list[Any],
    *,
    now_ts: float | None = None,
    max_age_seconds: float = PENDING_CONFIRMATION_MAX_AGE_SECONDS,
    max_turns: int = PENDING_CONFIRMATION_MAX_TURNS,
) -> list[dict[str, Any]]:
  """Return deduplicated, unresolved, and non-expired pending confirmations."""
  resolved_ids: set[str] = set()
  ordinary_turn_indices: list[int] = []
  for idx, ev in enumerate(events):
    if _is_ordinary_user_turn(ev):
      ordinary_turn_indices.append(idx)
    ev_content = getattr(ev, "content", None)
    for part in getattr(ev_content, "parts", None) or []:
      fr = getattr(part, "function_response", None)
      if fr and fr.name == "adk_request_confirmation" and fr.id:
        resolved_ids.add(fr.id)

  effective_now = time.time() if now_ts is None else now_ts
  latest_by_key: dict[str, dict[str, Any]] = {}
  for idx, ev in enumerate(events):
    items = extract_pending_confirmations([ev])
    if not items:
      continue
    turns_after = sum(1 for turn_idx in ordinary_turn_indices if turn_idx > idx)
    if turns_after >= max_turns:
      continue
    ev_ts = getattr(ev, "timestamp", None)
    expires_at: str | None = None
    if isinstance(ev_ts, (int, float)) and ev_ts > 0:
      if (effective_now - float(ev_ts)) > max_age_seconds:
        continue
      expires_at = datetime.fromtimestamp(float(ev_ts) + max_age_seconds, tz=UTC).isoformat()

    for item in items:
      if item["approval_id"] in resolved_ids:
        continue
      item = {**item, "expires_in_turns": max_turns - turns_after}
      if expires_at is not None:
        item = {**item, "expires_at": expires_at}
      raw_args = item.get("args")
      gate_args = raw_args if isinstance(raw_args, dict) else None
      gate_key = make_confirmation_key(str(item.get("tool_name", "")), gate_args)
      latest_by_key.pop(gate_key, None)
      latest_by_key[gate_key] = item

  return list(latest_by_key.values())


def build_confirmation_response_content(approval_id: str, confirmed: bool) -> types.Content:
  """Build FunctionResponse Content required to resume an adk_request_confirmation pause."""
  return types.Content(
      role="user",
      parts=[
          types.Part(
              function_response=types.FunctionResponse(
                  id=approval_id,
                  name="adk_request_confirmation",
                  response={"confirmed": confirmed},
              )
          )
      ],
  )
