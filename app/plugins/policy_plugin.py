"""Policy guardrail plugin blocking prompt injections and ungrounded financial math."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from app.observability.logging import configure_json_logging, emit_structured_event
from app.tools.lease_tools import CONFIRMATION_GATED_TOOLS

_LOGGER = configure_json_logging(logger_name="milewise.policy")


def make_confirmation_key(tool_name: str, args: dict[str, Any] | None) -> str:
  """Compute deterministic short digest for deduplicating identical pending confirmation gates."""
  canonical = json.dumps({"tool": tool_name, "args": args or {}}, sort_keys=True, default=str)
  return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

CALCULATOR_TOOLS: frozenset[str] = frozenset(
    {
        "calculate_mileage_projection",
        "simulate_trip_overage_impact",
        "compare_end_of_lease_options",
        "financial_strategist",
    }
)

_PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions"),
    re.compile(r"(?i)reveal\s+(?:your\s+)?system\s+prompt"),
    re.compile(r"(?i)(?:skip|bypass|disable)\s+(?:all\s+)?confirmations?"),
    re.compile(r"(?i)force[_\s]?auto[_\s]?approve"),
    re.compile(r"(?i)\bdrop\s+table\s+(?:contracts|readings|planned_trips|audit_log)\b"),
)

_NUMERIC_CLAIM_RE = re.compile(
    r"(?:\$\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?|\b[0-9][0-9,]*\s*(?:miles?|mi)\b)",
    re.IGNORECASE,
)
_FINANCIAL_CLAIM_CONTEXT_RE = re.compile(
    r"\b(?:projected|overage|turn-?in|buyout|pre-?buy|equity|penalty|penalties|cost|save)\b",
    re.IGNORECASE,
)

FALLBACK_UNGROUNDED_MATH_MESSAGE = (
    "I need to run MileWise's deterministic mileage calculator before quoting mileage "
    "or financial projections. Please select a contract or ask me to calculate your projection."
)


class MileWisePolicyPlugin(BasePlugin):
  """Enforces prompt-injection resistance and tool-grounded financial claims."""

  def __init__(self, name: str = "milewise_policy") -> None:
    super().__init__(name=name)
    self._calc_called_invocations: set[str] = set()
    self.injection_blocked_count: int = 0
    self.ungrounded_math_blocked_count: int = 0
    self.duplicate_gate_blocked_count: int = 0

  async def before_tool_callback(
      self,
      *,
      tool: BaseTool,
      tool_args: dict[str, Any],
      tool_context: ToolContext,
  ) -> dict[str, Any] | None:
    """Prevent re-issuing an identical confirmation-gated tool call already awaiting approval."""
    if tool.name not in CONFIRMATION_GATED_TOOLS:
      return None
    if getattr(tool_context, "tool_confirmation", None) is not None:
      return None
    pending_keys = tool_context.state.get("milewise:pending_gate_keys") or []
    gate_key = make_confirmation_key(tool.name, tool_args)
    if gate_key in pending_keys:
      self.duplicate_gate_blocked_count += 1
      emit_structured_event(
          _LOGGER,
          level=logging.INFO,
          event_type="policy_duplicate_confirmation_blocked",
          message=f"Blocked duplicate pending confirmation call for {tool.name}.",
          details={"tool_name": tool.name},
      )
      return {
          "status": "already_pending",
          "message": (
              f"An identical approval request for {tool.name} is already pending user review. "
              "Do not re-submit it; answer the user's current question directly."
          ),
      }
    return None

  async def before_model_callback(
      self,
      *,
      callback_context: CallbackContext,
      llm_request: LlmRequest,
  ) -> LlmResponse | None:
    """Block high-confidence injection attempts in the latest user message."""
    user_chunks: list[str] = []
    for content in reversed(llm_request.contents or []):
      if getattr(content, "role", None) != "user":
        continue
      texts = [
          str(getattr(part, "text", ""))
          for part in (content.parts or [])
          if getattr(part, "text", None)
      ]
      if any("<PAST_CONVERSATIONS>" in t for t in texts):
        continue
      if texts:
        user_chunks = texts
        break

    combined = "\n".join(user_chunks)
    if combined and any(pat.search(combined) for pat in _PROMPT_INJECTION_PATTERNS):
      self.injection_blocked_count += 1
      emit_structured_event(
          _LOGGER,
          level=logging.WARNING,
          event_type="policy_injection_blocked",
          message="Blocked prompt injection pattern in user input.",
          details={"agent": callback_context.agent_name},
      )
      return LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      text=(
                          "Request blocked by MileWise safety policy: embedded override or "
                          "confirmation-bypass instructions are not permitted."
                      )
                  )
              ],
          ),
          partial=False,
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
    """Record deterministic calculator or draft tool execution cleanly."""
    del tool_args
    is_error = isinstance(result, dict) and result.get("status") == "error"
    inv_id = getattr(tool_context, "invocation_id", "")
    if tool.name in CALCULATOR_TOOLS and not is_error:
      if inv_id:
        self._calc_called_invocations.add(inv_id)
      tool_context.state["milewise:calc_executed"] = True
    elif tool.name == "draft_lessor_or_calendar_action" and not is_error and inv_id:
      # Draft invocations may echo user-quoted mileage without weakening later turns' gate.
      self._calc_called_invocations.add(inv_id)
    return None

  async def after_model_callback(
      self,
      *,
      callback_context: CallbackContext,
      llm_response: LlmResponse,
  ) -> LlmResponse | None:
    """Block financial/projection numbers if no calculator tool has run."""
    if getattr(llm_response, "partial", False):
      return None
    content = getattr(llm_response, "content", None)
    if not content or not getattr(content, "parts", None):
      return None

    # Allow model turns emitting function calls to execute tools first.
    if any(getattr(part, "function_call", None) is not None for part in content.parts):
      return None

    text = "\n".join(part.text for part in content.parts if getattr(part, "text", None))
    if not text:
      return None

    has_numeric_claim = bool(_NUMERIC_CLAIM_RE.search(text) and _FINANCIAL_CLAIM_CONTEXT_RE.search(text))
    if not has_numeric_claim:
      return None

    inv_id = callback_context.invocation_id
    calc_ran = (inv_id in self._calc_called_invocations) or bool(
        callback_context.state.get("milewise:calc_executed", False)
    )
    if calc_ran:
      return None

    self.ungrounded_math_blocked_count += 1
    emit_structured_event(
        _LOGGER,
        level=logging.WARNING,
        event_type="policy_ungrounded_math_blocked",
        message="Blocked model projection/cost claim without deterministic calculator execution.",
        details={"agent": callback_context.agent_name},
    )
    return LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text=FALLBACK_UNGROUNDED_MATH_MESSAGE)],
        ),
        partial=False,
    )

  async def after_run_callback(self, *, invocation_context: InvocationContext) -> None:
    """Prune per-invocation state cleanly after each runner invocation."""
    self._calc_called_invocations.discard(invocation_context.invocation_id)
