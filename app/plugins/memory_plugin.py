"""Server-side async memory enqueue plugin using current-turn scrubbed events."""

from __future__ import annotations

import asyncio
import logging

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from app.observability.logging import configure_json_logging, emit_structured_event
from app.security.pii_redactor import PiiRedactor

_LOGGER = configure_json_logging(logger_name="milewise.memory")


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
