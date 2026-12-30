"""Observability plugin: ingress PII redaction, intent/outcome JSON logs, OTel spans."""

from __future__ import annotations

import logging
import time
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from app.observability.logging import configure_json_logging, emit_structured_event
from app.observability.tracing import get_tracer
from app.security.pii_redactor import PiiRedactor

_LOGGER = configure_json_logging(logger_name="milewise.observability")


class MileWiseObservabilityPlugin(BasePlugin):
  """Scrubs user messages before session save and emits intent/outcome logs + OTel spans."""

  def __init__(self, name: str = "milewise_observability") -> None:
    super().__init__(name=name)
    self._tool_start_times: dict[tuple[str, str], float] = {}
    self.redacted_ingress_count: int = 0
    self.tool_intent_count: int = 0
    self.tool_outcome_count: int = 0

  async def on_user_message_callback(
      self,
      *,
      invocation_context: InvocationContext,
      user_message: types.Content,
  ) -> types.Content | None:
    """Scrub chat PII prior to ADK persisting the message into Session storage."""
    changed = False
    scrubbed_parts: list[types.Part] = []
    for part in user_message.parts or []:
      text = getattr(part, "text", None)
      if text is not None:
        clean_text = PiiRedactor.scrub_text(text)
        if clean_text != text:
          changed = True
        scrubbed_parts.append(types.Part(text=clean_text))
      else:
        scrubbed_parts.append(part)

    if not changed:
      return None

    self.redacted_ingress_count += 1
    emit_structured_event(
        _LOGGER,
        level=logging.INFO,
        event_type="ingress_pii_redacted",
        message="Scrubbed sensitive identifiers from incoming user message prior to persistence.",
        user_id=invocation_context.user_id,
        session_id=invocation_context.session.id,
    )
    return types.Content(role=user_message.role or "user", parts=scrubbed_parts)

  async def before_model_callback(
      self,
      *,
      callback_context: CallbackContext,
      llm_request: LlmRequest,
  ) -> None:
    """Record model routing decision for trace diagnostics."""
    session = callback_context.session
    emit_structured_event(
        _LOGGER,
        level=logging.INFO,
        event_type="model_route",
        message="Routing turn to configured model.",
        user_id=session.user_id,
        session_id=session.id,
        details={
            "agent": callback_context.agent_name,
            "model": llm_request.model or "",
        },
    )
    return None

  async def before_tool_callback(
      self,
      *,
      tool: BaseTool,
      tool_args: dict[str, Any],
      tool_context: ToolContext,
  ) -> dict[str, Any] | None:
    """Log intended tool invocation with PII-scrubbed arguments."""
    call_key = (
        tool_context.invocation_id,
        tool_context.function_call_id or tool.name,
    )
    self._tool_start_times[call_key] = time.perf_counter()
    self.tool_intent_count += 1

    emit_structured_event(
        _LOGGER,
        level=logging.INFO,
        event_type="tool_intent",
        message=f"Invoking tool {tool.name}",
        user_id=tool_context.user_id,
        session_id=tool_context.session.id,
        details={
            "tool_name": tool.name,
            "function_call_id": tool_context.function_call_id or "",
            "args": PiiRedactor.scrub_dict(tool_args),
        },
    )
    return None

  async def after_tool_callback(
      self,
      *,
      tool: BaseTool,
      tool_args: dict[str, Any],
      tool_context: ToolContext,
      result: Any,
  ) -> dict[str, Any] | None:
    """Record tool outcome JSON log and OpenTelemetry child span (without message content)."""
    del tool_args
    call_key = (
        tool_context.invocation_id,
        tool_context.function_call_id or tool.name,
    )
    t0 = self._tool_start_times.pop(call_key, None)
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2) if t0 is not None else 0.0
    status = str(result.get("status", "ok")) if isinstance(result, dict) else "ok"
    result_keys = sorted(result.keys()) if isinstance(result, dict) else [type(result).__name__]
    self.tool_outcome_count += 1

    tracer = get_tracer()
    with tracer.start_as_current_span(f"milewise.tool.{tool.name}") as span:
      span.set_attribute("tool.name", tool.name)
      span.set_attribute("tool.status", status)
      span.set_attribute("tool.duration_ms", duration_ms)
      span.set_attribute("milewise.invocation_id", tool_context.invocation_id)

      emit_structured_event(
          _LOGGER,
          level=logging.INFO,
          event_type="tool_outcome",
          message=f"Completed tool {tool.name}",
          user_id=tool_context.user_id,
          session_id=tool_context.session.id,
          details={
              "tool_name": tool.name,
              "status": status,
              "duration_ms": duration_ms,
              "result_keys": result_keys,
          },
      )
    return None

  async def after_run_callback(self, *, invocation_context: InvocationContext) -> None:
    """Clean any orphaned tool timer entries from failed/paused calls."""
    inv_id = invocation_context.invocation_id
    stale_keys = [k for k in self._tool_start_times if k[0] == inv_id]
    for k in stale_keys:
      self._tool_start_times.pop(k, None)
