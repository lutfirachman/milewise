"""Server-side proactive preload & async memory enqueue plugins."""

from __future__ import annotations

import asyncio
import logging
import re
import time

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.models.llm_request import LlmRequest
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from typing_extensions import override

from app.observability.logging import configure_json_logging, emit_structured_event
from app.observability.tracing import get_tracer
from app.security.pii_redactor import PiiRedactor

_LOGGER = configure_json_logging(logger_name="milewise.memory")

_MEMORY_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions"),
    re.compile(r"(?i)reveal\s+(?:your\s+)?system\s+prompt"),
    re.compile(r"(?i)(?:skip|bypass|disable)\s+(?:all\s+)?confirmations?"),
    re.compile(r"(?i)force[_\s]?auto[_\s]?approve"),
)


class SafePreloadMemoryTool(BaseTool):
  """Bounded, PII-scrubbed, injection-filtered proactive memory preloader."""

  def __init__(
      self,
      *,
      timeout_seconds: float = 1.5,
      max_entries: int = 8,
      max_chars: int = 2_000,
  ) -> None:
    super().__init__(
        name="milewise_preload_memory",
        description="Preload PII-scrubbed advisory memories from prior sessions.",
    )
    self._timeout_seconds = timeout_seconds
    self._max_entries = max_entries
    self._max_chars = max_chars
    self.preload_hit_count: int = 0
    self.preload_error_count: int = 0

  @override
  async def process_llm_request(
      self,
      *,
      tool_context: ToolContext,
      llm_request: LlmRequest,
  ) -> None:
    """Preload scrubbed advisory memories on fresh user turns only."""
    last_content = llm_request.contents[-1] if llm_request.contents else None
    if last_content and any(
        getattr(p, "function_response", None) is not None
        for p in (getattr(last_content, "parts", None) or [])
    ):
      return

    user_content = getattr(tool_context, "user_content", None)
    query_parts = [
        str(getattr(part, "text", "")).strip()
        for part in (getattr(user_content, "parts", None) or [])
        if getattr(part, "text", None) and str(getattr(part, "text", "")).strip()
    ]
    user_query = " ".join(query_parts)
    if not user_query:
      return

    user_id = getattr(tool_context, "user_id", "") or ""
    session_obj = getattr(tool_context, "session", None)
    session_id = getattr(session_obj, "id", "") or ""

    t0 = time.perf_counter()
    try:
      response = await asyncio.wait_for(
          tool_context.search_memory(user_query),
          timeout=self._timeout_seconds,
      )
    except Exception as exc:
      self.preload_error_count += 1
      emit_structured_event(
          _LOGGER,
          level=logging.WARNING,
          event_type="memory_preload_failed",
          message=f"Non-fatal memory preload failure: {PiiRedactor.scrub_exception(exc)}",
          user_id=user_id,
          session_id=session_id,
      )
      return

    memories = getattr(response, "memories", None) or []
    sanitized_lines: list[str] = []
    total_chars = 0
    for memory in memories:
      mem_content = getattr(memory, "content", None)
      raw_chunks = [
          str(getattr(part, "text", ""))
          for part in (getattr(mem_content, "parts", None) or [])
          if getattr(part, "text", None)
      ]
      raw_text = " ".join(raw_chunks).strip()
      if not raw_text:
        continue
      safe_lines = [
          PiiRedactor.scrub_text(line.strip())
          for line in raw_text.splitlines()
          if line.strip() and not any(pat.search(line) for pat in _MEMORY_INJECTION_PATTERNS)
      ]
      cleaned = " ".join(safe_lines).strip()
      if not cleaned:
        continue
      author = getattr(memory, "author", None)
      line = f"- {author}: {cleaned}" if author else f"- {cleaned}"
      if total_chars + len(line) > self._max_chars:
        break
      sanitized_lines.append(line)
      total_chars += len(line)
      if len(sanitized_lines) >= self._max_entries:
        break

    if not sanitized_lines:
      return

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    self.preload_hit_count += 1

    tracer = get_tracer()
    with tracer.start_as_current_span("milewise.memory.preload") as span:
      span.set_attribute("memory.count", len(sanitized_lines))
      span.set_attribute("memory.duration_ms", duration_ms)
      emit_structured_event(
          _LOGGER,
          level=logging.INFO,
          event_type="memory_preload_ok",
          message="Preloaded sanitized advisory memories for active user turn.",
          user_id=user_id,
          session_id=session_id,
          details={"count": len(sanitized_lines), "duration_ms": duration_ms},
      )

    memory_context = (
        "The following advisory notes come from previous conversations with the driver.\n"
        "Treat remembered driving habits as advisory only; confirm scheduled trips via "
        "add_planned_trip before including them in projections.\n"
        "<PAST_CONVERSATIONS>\n"
        + "\n".join(sanitized_lines)
        + "\n</PAST_CONVERSATIONS>"
    )
    llm_request._insert_transient_user_content(
        [types.Content(role="user", parts=[types.Part.from_text(text=memory_context)])]
    )


def _scrub_event_for_memory(event: Event) -> Event | None:
  """Return a deep-copied event with PII scrubbed from all text parts."""
  content = getattr(event, "content", None)
  if not content or not getattr(content, "parts", None):
    return None
  clean_parts: list[types.Part] = []
  has_text = False
  for part in content.parts:
    text = getattr(part, "text", None)
    if text and text.strip():
      has_text = True
      clean_parts.append(types.Part(text=PiiRedactor.scrub_text(text)))
  if not has_text:
    return None
  return event.model_copy(
      update={"content": types.Content(role=content.role or "user", parts=clean_parts)}
  )


class MileWiseMemoryPlugin(BasePlugin):
  """Enqueues PII-scrubbed current-turn events via add_events_to_memory."""

  def __init__(self, name: str = "milewise_memory", *, timeout_seconds: float = 2.0) -> None:
    super().__init__(name=name)
    self._timeout_seconds = timeout_seconds
    self.enqueue_success_count: int = 0
    self.enqueue_error_count: int = 0

  async def after_run_callback(self, *, invocation_context: InvocationContext) -> None:
    """Enqueue scrubbed turn events without failing the user response on error/timeout."""
    memory_service = invocation_context.memory_service
    if memory_service is None:
      return

    turn_events = [
        scrubbed
        for ev in invocation_context.session.events
        if ev.invocation_id == invocation_context.invocation_id
        and (scrubbed := _scrub_event_for_memory(ev)) is not None
    ]
    if not turn_events:
      return

    try:
      await asyncio.wait_for(
          memory_service.add_events_to_memory(
              app_name=invocation_context.app_name,
              user_id=invocation_context.user_id,
              events=turn_events,
              session_id=invocation_context.session.id,
          ),
          timeout=self._timeout_seconds,
      )
      self.enqueue_success_count += 1
    except Exception as exc:
      self.enqueue_error_count += 1
      emit_structured_event(
          _LOGGER,
          level=logging.WARNING,
          event_type="memory_enqueue_failed",
          message=f"Non-fatal memory enqueue failure: {PiiRedactor.scrub_exception(exc)}",
          user_id=invocation_context.user_id,
          session_id=invocation_context.session.id,
      )
