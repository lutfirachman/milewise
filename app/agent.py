"""ADK 2.17.1 multi-agent App builder, session/memory factories, and ephemeral PDF runner."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
from google.genai import types

from app.config import Settings
from app.models.schemas import ExtractedLeaseTerms
from app.observability.tracing import enforce_no_content_capture_env
from app.plugins import MileWiseMemoryPlugin, MileWiseObservabilityPlugin, MileWisePolicyPlugin
from app.prompts import (
    build_concierge_instruction,
    build_extractor_instruction,
    build_strategist_instruction,
)
from app.security.pdf_validator import validate_pdf_bytes
from app.security.pii_redactor import PiiRedactor
from app.storage.service import LedgerService
from app.tools import LeaseToolsetBundle, build_lease_tools

PdfLlmParser = Callable[[bytes, str], Awaitable[ExtractedLeaseTerms]]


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
      mode="single_turn",
      instruction=build_extractor_instruction(settings.default_timezone),
      tools=[extract_tool],
  )

  financial_strategist = LlmAgent(
      name="financial_strategist",
      description="Read-only lease financial strategist for turn-in, pre-buy, buyout, and trip trade-offs.",
      model=pro_model,
      mode="single_turn",
      instruction=build_strategist_instruction(settings.default_timezone),
      tools=list(toolset.read_only_tools),
  )

  root_agent = LlmAgent(
      name="milewise_concierge",
      model=flash_model,
      include_contents="default",
      instruction=build_concierge_instruction(settings.default_timezone),
      tools=list(toolset.adk_tools),
      sub_agents=[contract_extractor, financial_strategist],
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


async def extract_contract_ephemeral(
    pdf_bytes: bytes,
    filename: str,
    settings: Settings,
    ledger_service: LedgerService,
    *,
    llm_parser: PdfLlmParser | None = None,
) -> ExtractedLeaseTerms:
  """Validate and extract lease clauses in memory without persisting PDF bytes to storage/sessions."""
  validated = validate_pdf_bytes(
      pdf_bytes,
      max_bytes=settings.pdf_max_bytes,
      max_pages=settings.pdf_max_pages,
  )

  if llm_parser is not None:
    terms = await llm_parser(pdf_bytes, filename)
    return terms

  bundle = build_lease_tools(ledger_service)
  raw_dict = bundle.raw_functions["extract_lease_contract_terms"](
      validated.extracted_text, filename
  )
  return ExtractedLeaseTerms.model_validate(raw_dict)


async def run_ephemeral_pdf_runner(
    pdf_bytes: bytes,
    filename: str,
    settings: Settings,
    *,
    model: str | BaseLlm | None = None,
) -> str:
  """Run a throwaway single-turn PDF inspection Runner that never saves session events to DB."""
  extractor = LlmAgent(
      name="ephemeral_pdf_extractor",
      model=model or settings.pro_model,
      mode="single_turn",
      instruction=build_extractor_instruction(settings.default_timezone),
  )
  ephemeral_sessions = InMemorySessionService()
  session = await ephemeral_sessions.create_session(app_name="milewise_pdf", user_id="ephemeral")
  runner = Runner(app_name="milewise_pdf", agent=extractor, session_service=ephemeral_sessions)
  content = types.Content(
      role="user",
      parts=[
          types.Part.from_text(text=f"Extract lease fields from uploaded PDF '{filename}'."),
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
      hint = tc_dict.get("hint") or getattr(tool_conf, "hint", "") or ""
      pending.append(
          {
              "approval_id": fc.id,
              "invocation_id": ev.invocation_id,
              "original_function_call_id": orig_id,
              "tool_name": orig_fc.get("name", ""),
              "args": PiiRedactor.scrub_dict(dict(orig_fc.get("args") or {})),
              "hint": PiiRedactor.scrub_text(hint),
              "payload": PiiRedactor.scrub_dict(dict(payload) if isinstance(payload, dict) else {}),
          }
      )
  return pending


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
