"""Policy guardrail plugin blocking prompt injections and ungrounded financial math."""

from __future__ import annotations

import hashlib
import json
import logging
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
from app.security.prompt_patterns import (
    contains_injection,
    extract_claim_numbers,
    extract_trusted_numbers,
    is_financial_claim,
)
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

# Session-state key holding the invocation id of the turn whose calculator ran.
# Storing the id (not a boolean) re-arms the gate on every new user turn while
# still surviving a HITL pause/resume, which reuses the same invocation id.
CALC_INVOCATION_STATE_KEY = "milewise:calc_invocation_id"
TURN_TRUSTED_NUMBERS_STATE_KEY = "milewise:turn_trusted_numbers"
_AUTO_RECALC_AGENTS = frozenset({"milewise_concierge", "financial_strategist"})

FALLBACK_UNGROUNDED_MATH_MESSAGE = (
    "I need to run MileWise's deterministic mileage calculator before quoting mileage "
    "or financial projections. Please select a contract or ask me to calculate your projection."
)
FALLBACK_UNGROUNDED_MATH_ACTIVE_CONTRACT_MESSAGE = (
    "I need to recalculate that from your active lease ledger before quoting mileage "
    "or financial figures. Please ask again to run a fresh calculation."
)


class MileWisePolicyPlugin(BasePlugin):
  """Enforces prompt-injection resistance and tool-grounded financial claims."""

  def __init__(self, name: str = "milewise_policy") -> None:
    super().__init__(name=name)
    self._calc_called_invocations: set[str] = set()
    self._auto_recalc_invocations: set[str] = set()
    self._turn_trusted_numbers: dict[str, set[str]] = {}
    self.injection_blocked_count: int = 0
    self.ungrounded_math_blocked_count: int = 0
    self.auto_recalc_count: int = 0
    self.duplicate_gate_blocked_count: int = 0

  def _record_trusted_numbers(self, inv_id: str, state: Any, numbers: set[str]) -> None:
    """Record trusted numbers scoped strictly to the active invocation id."""
    if not inv_id or not numbers:
      return
    mem_bucket = self._turn_trusted_numbers.setdefault(inv_id, set())
    mem_bucket.update(numbers)
    if state is None:
      return
    existing = state.get(TURN_TRUSTED_NUMBERS_STATE_KEY)
    prior_nums: set[str] = set()
    if isinstance(existing, dict) and existing.get("inv_id") == inv_id:
      prior_nums = {str(x) for x in (existing.get("nums") or [])}
    merged = sorted(prior_nums | mem_bucket)
    state[TURN_TRUSTED_NUMBERS_STATE_KEY] = {"inv_id": inv_id, "nums": merged}

  def _get_trusted_numbers(self, inv_id: str, state: Any) -> set[str]:
    """Return trusted numeric tokens recorded during the current invocation."""
    if not inv_id:
      return set()
    trusted = set(self._turn_trusted_numbers.get(inv_id, ()))
    if state is not None:
      stored = state.get(TURN_TRUSTED_NUMBERS_STATE_KEY)
      if isinstance(stored, dict) and stored.get("inv_id") == inv_id:
        trusted.update(str(x) for x in (stored.get("nums") or []))
    return trusted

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
    # Request-scoped context (preloaded memory) is recognised by object identity,
    # never by its text, so a user cannot dodge screening by typing the memory tag.
    transient = list(getattr(llm_request, "_transient_user_contents", None) or [])
    user_chunks: list[str] = []
    for content in reversed(llm_request.contents or []):
      if getattr(content, "role", None) != "user":
        continue
      if any(content is injected for injected in transient):
        continue
      texts = [
          str(getattr(part, "text", ""))
          for part in (content.parts or [])
          if getattr(part, "text", None)
      ]
      if texts:
        user_chunks = texts
        break

    inv_id = getattr(callback_context, "invocation_id", "") or ""
    state = getattr(callback_context, "state", None)
    transient_texts = [
        str(getattr(part, "text", ""))
        for item in transient
        for part in (getattr(item, "parts", None) or [])
        if getattr(part, "text", None)
    ]
    trusted_from_inputs = extract_trusted_numbers(user_chunks) | extract_trusted_numbers(
        transient_texts
    )
    self._record_trusted_numbers(inv_id, state, trusted_from_inputs)

    combined = "\n".join(user_chunks)
    if combined and contains_injection(combined):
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
    inv_id = getattr(tool_context, "invocation_id", "") or ""
    state = getattr(tool_context, "state", None)
    if not is_error and inv_id:
      self._record_trusted_numbers(inv_id, state, extract_trusted_numbers(result))
    if tool.name in CALCULATOR_TOOLS and not is_error:
      if inv_id:
        self._calc_called_invocations.add(inv_id)
        if state is not None:
          state[CALC_INVOCATION_STATE_KEY] = inv_id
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
    """Ensure model financial/mileage claims are grounded in this turn's tools or inputs."""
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

    if not is_financial_claim(text):
      return None

    inv_id = getattr(callback_context, "invocation_id", "") or ""
    state = getattr(callback_context, "state", None)
    calc_ran = bool(inv_id) and (
        inv_id in self._calc_called_invocations
        or (state is not None and state.get(CALC_INVOCATION_STATE_KEY) == inv_id)
    )
    if calc_ran:
      return None

    claim_nums = extract_claim_numbers(text)
    if claim_nums and claim_nums.issubset(self._get_trusted_numbers(inv_id, state)):
      return None

    agent_name = getattr(callback_context, "agent_name", "") or ""
    active_cid = state.get("active_contract_id") if state is not None else None
    if (
        inv_id
        and inv_id not in self._auto_recalc_invocations
        and agent_name in _AUTO_RECALC_AGENTS
        and isinstance(active_cid, str)
        and active_cid.strip()
    ):
      self._auto_recalc_invocations.add(inv_id)
      self.auto_recalc_count += 1
      emit_structured_event(
          _LOGGER,
          level=logging.INFO,
          event_type="policy_ungrounded_math_auto_recalc",
          message="Triggering calculate_mileage_projection before quoting lease figures.",
          details={"agent": agent_name, "contract_id": active_cid},
      )
      return LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      function_call=types.FunctionCall(
                          id=f"auto_recalc_{inv_id[:12]}",
                          name="calculate_mileage_projection",
                          args={"contract_id": active_cid},
                      ),
                      # Gemini 3 models reject synthetic FunctionCall parts in history
                      # unless the explicit validator bypass signature is present.
                      thought_signature=b"skip_thought_signature_validator",
                  )
              ],
          ),
          partial=False,
      )

    self.ungrounded_math_blocked_count += 1
    emit_structured_event(
        _LOGGER,
        level=logging.WARNING,
        event_type="policy_ungrounded_math_blocked",
        message="Blocked model projection/cost claim without deterministic calculator execution.",
        details={"agent": agent_name},
    )
    fallback_msg = (
        FALLBACK_UNGROUNDED_MATH_ACTIVE_CONTRACT_MESSAGE
        if isinstance(active_cid, str) and active_cid.strip()
        else FALLBACK_UNGROUNDED_MATH_MESSAGE
    )
    return LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text=fallback_msg)],
        ),
        partial=False,
    )

  async def after_run_callback(self, *, invocation_context: InvocationContext) -> None:
    """Prune per-invocation state cleanly after each runner invocation."""
    inv_id = invocation_context.invocation_id
    self._calc_called_invocations.discard(inv_id)
    self._auto_recalc_invocations.discard(inv_id)
    self._turn_trusted_numbers.pop(inv_id, None)
