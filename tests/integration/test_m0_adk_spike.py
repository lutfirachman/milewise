"""M0 ADK 2.17.1 verification spike for SQLite and live VertexAiSessionService.

Validates:
1. Chat-root multi-turn context retention (``include_contents='default'``).
2. ``EventsCompactionConfig(compaction_interval=5, overlap_size=1)`` compaction
   event persistence and Turn 6 recall from a fresh ``Runner``.
3. ``FunctionTool(require_confirmation=True)`` pause/resume across fresh
   ``Runner`` instances, including pending confirmation preservation across a
   compaction boundary and ``raw_event`` persistence on ``VertexAiSessionService``.
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from google.adk.agents import LlmAgent
from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService, VertexAiSessionService
from google.adk.tools import FunctionTool
from google.genai import types
from pydantic import PrivateAttr


def _extract_request_text(llm_request: LlmRequest) -> str:
  """Flatten text parts from all contents in an LlmRequest."""
  chunks: list[str] = []
  for content in llm_request.contents or []:
    for part in content.parts or []:
      if getattr(part, "text", None):
        chunks.append(part.text)
      compaction_summary = getattr(part, "text", None)
      if compaction_summary:
        chunks.append(compaction_summary)
  return "\n".join(chunks)


def _find_confirmation_call(events: list[Any]) -> dict[str, str] | None:
  """Return approval_id and invocation_id for the first pending HITL event."""
  for event in events:
    content = getattr(event, "content", None)
    if not content or not getattr(content, "parts", None):
      continue
    for part in content.parts:
      fc = getattr(part, "function_call", None)
      if fc and fc.name == "adk_request_confirmation" and fc.id:
        return {
            "approval_id": fc.id,
            "invocation_id": event.invocation_id,
        }
  return None


def _build_confirmation_reply(approval_id: str, confirmed: bool) -> types.Content:
  """Construct the FunctionResponse message required to resume ADK HITL."""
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


def _final_text(events: list[Any]) -> str:
  """Collect final non-partial text emitted by the model."""
  texts: list[str] = []
  for event in events:
    if getattr(event, "partial", False):
      continue
    content = getattr(event, "content", None)
    if not content or getattr(content, "role", None) != "model":
      continue
    for part in content.parts or []:
      if getattr(part, "text", None):
        texts.append(part.text)
  return "\n".join(texts)


class _ScriptedSpikeLlm(BaseLlm):
  """Deterministic fake BaseLlm recording observed LlmRequest prompts."""

  _recorded_requests: list[str] = PrivateAttr(default_factory=list)
  _call_seq: int = PrivateAttr(default=0)

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    prompt_blob = _extract_request_text(llm_request)
    self._recorded_requests.append(prompt_blob)
    self._call_seq += 1

    # Detect compaction summarizer prompt.
    sys_inst = str(getattr(llm_request.config, "system_instruction", "") or "")
    if "summarize" in sys_inst.lower() or "conversation history" in prompt_blob.lower():
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      text="Compacted summary: User lease cap is 36,000 miles on a 2026 Civic Touring."
                  )
              ],
          ),
          partial=False,
      )
      return

    # Inspect latest user message and any function responses.
    last_content = llm_request.contents[-1] if llm_request.contents else None
    last_parts = list(last_content.parts or []) if last_content else []
    has_fr = any(getattr(p, "function_response", None) for p in last_parts)
    if has_fr:
      fr = next(p.function_response for p in last_parts if p.function_response)
      payload = fr.response or {}
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[types.Part(text=f"Tool completed: {payload}")],
          ),
          partial=False,
      )
      return

    latest_user_text = " ".join(p.text for p in last_parts if getattr(p, "text", None))
    if "save my lease" in latest_user_text.lower():
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      function_call=types.FunctionCall(
                          id=f"fc-save-{self._call_seq}",
                          name="save_lease_stub",
                          args={"total_miles_allowed": 36000},
                      )
                  )
              ],
          ),
          partial=False,
      )
      return

    if "what is my lease cap" in latest_user_text.lower():
      recalled = "36,000" if "36,000" in prompt_blob else "unknown"
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[types.Part(text=f"Your lease cap is {recalled} miles.")],
          ),
          partial=False,
      )
      return

    yield LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text=f"Ack: {latest_user_text}")],
        ),
        partial=False,
    )


async def _run_turn(
    runner: Runner,
    *,
    user_id: str,
    session_id: str,
    message: types.Content,
    invocation_id: str | None = None,
) -> list[Any]:
  """Consume one ADK runner invocation into a list of events."""
  events: list[Any] = []
  kwargs: dict[str, Any] = {
      "user_id": user_id,
      "session_id": session_id,
      "new_message": message,
  }
  if invocation_id is not None:
    kwargs["invocation_id"] = invocation_id
  async for event in runner.run_async(**kwargs):
    events.append(event)
  return events


async def test_m0_sqlite_compaction_and_hitl_resume(tmp_path: Path) -> None:
  """Verify Turn 2 recall, Turn 6 compacted recall, and cross-runner HITL resume on SQLite."""
  saved_allowances: list[int] = []

  def save_lease_stub(total_miles_allowed: int) -> dict[str, Any]:
    """Save a synthetic lease cap after user confirmation.

    Args:
      total_miles_allowed: Total contracted mileage allowance.

    Returns:
      Confirmation dict with saved mileage allowance.
    """
    saved_allowances.append(total_miles_allowed)
    return {"status": "saved", "total_miles_allowed": total_miles_allowed}

  db_path = tmp_path / "spike_sessions.db"
  session_service = DatabaseSessionService(db_url=f"sqlite+aiosqlite:///{db_path}")
  fake_llm = _ScriptedSpikeLlm(model="fake-flash")
  summary_llm = _ScriptedSpikeLlm(model="fake-summarizer")

  def build_app() -> App:
    root = LlmAgent(
        name="spike_root",
        model=fake_llm,
        include_contents="default",
        instruction="Remember lease details and call save_lease_stub when asked to save.",
        tools=[FunctionTool(save_lease_stub, require_confirmation=True)],
    )
    return App(
        name="milewise_spike",
        root_agent=root,
        resumability_config=ResumabilityConfig(is_resumable=True),
        events_compaction_config=EventsCompactionConfig(
            summarizer=LlmEventSummarizer(llm=summary_llm),
            compaction_interval=5,
            overlap_size=1,
        ),
    )

  session = await session_service.create_session(
      app_name="milewise_spike", user_id="u1"
  )
  runner1 = Runner(app=build_app(), session_service=session_service)

  # Turn 1 + Turn 2 recall
  await _run_turn(
      runner1,
      user_id="u1",
      session_id=session.id,
      message=types.Content(
          role="user",
          parts=[types.Part(text="My lease cap is 36,000 miles on a 2026 Civic Touring.")],
      ),
  )
  turn2_events = await _run_turn(
      runner1,
      user_id="u1",
      session_id=session.id,
      message=types.Content(role="user", parts=[types.Part(text="What is my lease cap?")]),
  )
  assert "36,000" in _final_text(turn2_events)

  # Turns 3-5 hit compaction_interval=5
  for turn_num in (3, 4, 5):
    await _run_turn(
        runner1,
        user_id="u1",
        session_id=session.id,
        message=types.Content(
            role="user",
            parts=[types.Part(text=f"Check-in note #{turn_num}: commuting normally.")],
        ),
    )

  reloaded_after_5 = await session_service.get_session(
      app_name="milewise_spike", user_id="u1", session_id=session.id
  )
  assert reloaded_after_5 is not None
  compaction_events = [
      ev
      for ev in reloaded_after_5.events
      if getattr(ev, "actions", None) and ev.actions.compaction is not None
  ]
  assert len(compaction_events) >= 1, "Expected compacted event after 5 invocations"

  # Fresh Runner instance (Turn 6) must recall 36,000 from compacted summary
  runner2 = Runner(app=build_app(), session_service=session_service)
  turn6_events = await _run_turn(
      runner2,
      user_id="u1",
      session_id=session.id,
      message=types.Content(role="user", parts=[types.Part(text="What is my lease cap?")]),
  )
  assert "36,000" in _final_text(turn6_events)

  # Turn 7 pauses on HITL confirmation without executing save_lease_stub
  pause_events = await _run_turn(
      runner2,
      user_id="u1",
      session_id=session.id,
      message=types.Content(role="user", parts=[types.Part(text="Please save my lease cap.")]),
  )
  approval = _find_confirmation_call(pause_events)
  assert approval is not None, "Expected adk_request_confirmation pause event"
  assert saved_allowances == []

  # New Runner instance resumes after HITL approval
  runner3 = Runner(app=build_app(), session_service=session_service)
  resumed_events = await _run_turn(
      runner3,
      user_id="u1",
      session_id=session.id,
      invocation_id=approval["invocation_id"],
      message=_build_confirmation_reply(approval["approval_id"], True),
  )
  assert saved_allowances == [36000]
  assert "36000" in _final_text(resumed_events)

  # Pending confirmation right across a compaction boundary (invocation 9 -> 10) still resumes
  session_boundary = await session_service.create_session(
      app_name="milewise_spike", user_id="u1"
  )
  runner4 = Runner(app=build_app(), session_service=session_service)
  for idx in range(1, 5):
    await _run_turn(
        runner4,
        user_id="u1",
        session_id=session_boundary.id,
        message=types.Content(role="user", parts=[types.Part(text=f"Prefill turn {idx}")]),
    )
  boundary_pause = await _run_turn(
      runner4,
      user_id="u1",
      session_id=session_boundary.id,
      message=types.Content(role="user", parts=[types.Part(text="Please save my lease cap.")]),
  )
  boundary_approval = _find_confirmation_call(boundary_pause)
  assert boundary_approval is not None
  runner5 = Runner(app=build_app(), session_service=session_service)
  await _run_turn(
      runner5,
      user_id="u1",
      session_id=session_boundary.id,
      invocation_id=boundary_approval["invocation_id"],
      message=_build_confirmation_reply(boundary_approval["approval_id"], True),
  )
  assert saved_allowances == [36000, 36000]


@pytest.mark.skipif(
    not os.getenv("RUN_LIVE_VERTEX_SPIKE"),
    reason="Set RUN_LIVE_VERTEX_SPIKE=1 to run the live VertexAiSessionService spike",
)
async def test_m0_live_vertex_session_compaction_and_hitl() -> None:
  """Verify live Gemini + VertexAiSessionService compaction and raw_event HITL resume."""
  project = os.environ["GOOGLE_CLOUD_PROJECT"]
  ae_location = os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", "us-central1")
  agent_engine_id = os.environ["AGENT_ENGINE_ID"]
  flash_model = os.environ.get("FLASH_MODEL", "gemini-3.8-flash")

  session_service = VertexAiSessionService(
      project=project,
      location=ae_location,
      agent_engine_id=agent_engine_id,
  )
  saved_allowances: list[int] = []

  def save_lease_stub(total_miles_allowed: int) -> dict[str, Any]:
    """Save a synthetic lease cap after user confirmation.

    Args:
      total_miles_allowed: Total contracted mileage allowance.

    Returns:
      Confirmation dict with saved mileage allowance.
    """
    saved_allowances.append(total_miles_allowed)
    return {"status": "saved", "total_miles_allowed": total_miles_allowed}

  def build_live_app() -> App:
    root = LlmAgent(
        name="milewise_spike_root",
        model=flash_model,
        include_contents="default",
        instruction=(
            "You are testing session continuity and tool confirmation. Remember lease numbers "
            "exactly. Only call save_lease_stub when explicitly asked to save the lease allowance."
        ),
        tools=[FunctionTool(save_lease_stub, require_confirmation=True)],
    )
    return App(
        name="milewise_spike_live",
        root_agent=root,
        resumability_config=ResumabilityConfig(is_resumable=True),
        events_compaction_config=EventsCompactionConfig(
            compaction_interval=5,
            overlap_size=1,
        ),
    )

  session = await session_service.create_session(
      app_name="milewise_spike_live",
      user_id="spike_tester",
  )
  try:
    runner1 = Runner(app=build_live_app(), session_service=session_service)
    await _run_turn(
        runner1,
        user_id="spike_tester",
        session_id=session.id,
        message=types.Content(
            role="user",
            parts=[
                types.Part(
                    text="Remember this exact fact: my lease cap is 36,000 miles on a 2026 Civic Touring."
                )
            ],
        ),
    )
    turn2 = await _run_turn(
        runner1,
        user_id="spike_tester",
        session_id=session.id,
        message=types.Content(
            role="user", parts=[types.Part(text="What is my lease cap? Reply with the number.")]
        ),
    )
    assert "36,000" in _final_text(turn2) or "36000" in _final_text(turn2)

    for note in (
        "Update 3: drove 120 miles locally.",
        "Update 4: weekend errands added 45 miles.",
        "Update 5: normal commute this week.",
    ):
      await _run_turn(
          runner1,
          user_id="spike_tester",
          session_id=session.id,
          message=types.Content(role="user", parts=[types.Part(text=note)]),
      )

    # Fresh Runner after compaction_interval=5
    runner2 = Runner(app=build_live_app(), session_service=session_service)
    reloaded = await session_service.get_session(
        app_name="milewise_spike_live",
        user_id="spike_tester",
        session_id=session.id,
    )
    assert reloaded is not None
    compactions = [
        ev
        for ev in reloaded.events
        if getattr(ev, "actions", None) and ev.actions.compaction is not None
    ]
    assert len(compactions) >= 1, (
        "Expected VertexAiSessionService to persist EventsCompactionConfig summary"
    )

    turn6 = await _run_turn(
        runner2,
        user_id="spike_tester",
        session_id=session.id,
        message=types.Content(
            role="user", parts=[types.Part(text="Remind me what my exact lease cap is.")]
        ),
    )
    assert "36,000" in _final_text(turn6) or "36000" in _final_text(turn6)

    # Live HITL pause -> verify raw_event confirmation persistence -> fresh Runner resume
    pause_events = await _run_turn(
        runner2,
        user_id="spike_tester",
        session_id=session.id,
        message=types.Content(
            role="user",
            parts=[types.Part(text="Call save_lease_stub now with total_miles_allowed=36000.")],
        ),
    )
    approval = _find_confirmation_call(pause_events)
    assert approval is not None, "Expected adk_request_confirmation on live model"
    assert saved_allowances == []

    paused_session = await session_service.get_session(
        app_name="milewise_spike_live",
        user_id="spike_tester",
        session_id=session.id,
    )
    assert paused_session is not None
    persisted_confirmations = [
        ev.actions.requested_tool_confirmations
        for ev in paused_session.events
        if getattr(ev, "actions", None) and ev.actions.requested_tool_confirmations
    ]
    assert persisted_confirmations, (
        "Expected requested_tool_confirmations to round-trip via raw_event in VertexAiSessionService"
    )

    runner3 = Runner(app=build_live_app(), session_service=session_service)
    resumed = await _run_turn(
        runner3,
        user_id="spike_tester",
        session_id=session.id,
        invocation_id=approval["invocation_id"],
        message=_build_confirmation_reply(approval["approval_id"], True),
    )
    assert saved_allowances == [36000]
    assert "36" in _final_text(resumed)
  finally:
    await session_service.delete_session(
        app_name="milewise_spike_live",
        user_id="spike_tester",
        session_id=session.id,
    )
