"""Regression tests for v0.3.0 prompt routing (a) and nested specialist tool transparency (b)."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from pathlib import Path

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.sessions import DatabaseSessionService
from google.genai import types

from app.config import Settings
from app.plugins.observability_plugin import (
    _MAX_NESTED_TOOL_INVOCATIONS,
    MileWiseObservabilityPlugin,
)
from app.prompts.constitution import build_concierge_instruction
from app.storage.sqlite_repo import SqliteLedgerRepository
from dashboard.main import create_app


class _ParentFlashRouterFakeLlm(BaseLlm):
  """Fake Flash concierge that delegates to financial_strategist on the first turn."""

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    last = llm_request.contents[-1] if llm_request.contents else None
    parts = list(last.parts or []) if last else []

    for part in parts:
      fr = getattr(part, "function_response", None)
      if fr and fr.name == "financial_strategist":
        resp_text = (
            fr.response.get("result")
            if isinstance(fr.response, dict)
            else str(fr.response or "")
        )
        yield LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=str(resp_text or "Strategy review complete."))],
            ),
            partial=False,
        )
        return

    text = "\n".join(str(getattr(p, "text", "")) for p in parts if getattr(p, "text", None))
    if "compare" in text.lower() or "should i" in text.lower():
      yield LlmResponse(
          content=types.Content(
              role="model",
              parts=[
                  types.Part(
                      function_call=types.FunctionCall(
                          id="fc-parent-strategist",
                          name="financial_strategist",
                          args={"request": text},
                      )
                  )
              ],
          ),
          partial=False,
      )
      return

    yield LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text="Direct follow-up with no strategist delegation.")],
        ),
        partial=False,
    )


class _NestedProStrategistFakeLlm(BaseLlm):
  """Fake Pro strategist that calls compare_end_of_lease_options and echoes exact tool figures."""

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    last = llm_request.contents[-1] if llm_request.contents else None
    parts = list(last.parts or []) if last else []

    for part in parts:
      fr = getattr(part, "function_response", None)
      if fr and fr.name == "compare_end_of_lease_options":
        resp = dict(fr.response or {}) if isinstance(fr.response, dict) else {}
        turn_in_cost = float(resp.get("turn_in_cost_usd", 0.0))
        buyout_equity = float(resp.get("buyout_net_equity_usd", 0.0))
        rec = str(resp.get("recommended_option", "turn_in"))
        yield LlmResponse(
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        text=(
                            f"Informational estimate: recommended option is {rec} "
                            f"(turn-in cost ${turn_in_cost:,.2f}, buyout net equity "
                            f"${buyout_equity:,.2f})."
                        )
                    )
                ],
            ),
            partial=False,
        )
        return

    contract_id = "c_nested_test"
    for content in llm_request.contents:
      for part in content.parts or []:
        t = str(getattr(part, "text", "") or "")
        if "active_contract_id=" in t:
          contract_id = t.split("active_contract_id=", 1)[1].split("]", 1)[0].strip()

    yield LlmResponse(
        content=types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(
                        id="fc-nested-compare",
                        name="compare_end_of_lease_options",
                        args={
                            "contract_id": contract_id,
                            "estimated_market_value_usd": 45000.0,
                            "prebuy_rate_usd_per_mile": 0.15,
                            "sales_tax_rate": 0.09125,
                        },
                    )
                )
            ],
        ),
        partial=False,
    )


def test_concierge_prompt_routes_explicit_lease_end_compare_directly() -> None:
  """Rule 2 must route explicit comparison parameters directly without Pro delegation."""
  instruction = build_concierge_instruction()
  assert "compare_end_of_lease_options directly (do NOT delegate to financial_strategist)" in instruction
  assert 'open-ended "should I" strategy questions' in instruction


async def test_nested_specialist_tool_calls_surface_in_chat_tool_results(
    tmp_path: Path,
) -> None:
  """Nested AgentTool calls must appear in top-level /api/chat tool_results without cross-turn bleed."""
  settings = Settings(
      _env_file=None,
      app_env="test",
      auth_mode="dev_local",
      public_base_url="http://testserver",
      sqlite_db_path=str(tmp_path / "nested.db"),
      session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'nested_sessions.db'}",
  )
  repo = SqliteLedgerRepository(settings.sqlite_db_path)
  flash_llm = _ParentFlashRouterFakeLlm(model="fake-flash")
  pro_llm = _NestedProStrategistFakeLlm(model="fake-pro")
  app = create_app(
      settings,
      ledger_repo=repo,
      session_service=DatabaseSessionService(db_url=settings.session_db_url),
      flash_model_override=flash_llm,
      pro_model_override=pro_llm,
      summarizer_llm=flash_llm,
  )

  try:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
      await client.get("/auth/login", follow_redirects=False)
      create_c = await client.post(
          "/api/contracts",
          json={
              "vehicle_name": "2026 Sedan Test",
              "start_date": "2026-01-01",
              "end_date": "2028-12-31",
              "duration_months": 36,
              "total_miles_allowed": 36_000,
              "excess_mile_rate_usd": 0.25,
              "start_odometer": 100,
              "residual_value_usd": 24_000,
              "disposition_fee_usd": 395,
              "purchase_option_fee_usd": 300,
          },
      )
      assert create_c.status_code == 201
      contract_id = create_c.json()["contract"]["contract_id"]

      turn1 = await client.post(
          "/api/chat",
          json={
              "contract_id": contract_id,
              "message": "Should I buy out or pre-buy miles given my lease pace? VIN 1HGBH41JXMN109186",
          },
      )
      assert turn1.status_code == 200
      payload1 = turn1.json()
      tool_names1 = [t["tool"] for t in payload1["tool_results"]]
      assert "financial_strategist>compare_end_of_lease_options" in tool_names1
      assert "financial_strategist" in tool_names1
      assert (
          tool_names1.index("financial_strategist>compare_end_of_lease_options")
          < tool_names1.index("financial_strategist")
      )
      serialized = json.dumps(payload1["tool_results"])
      assert "1HGBH41JXMN109186" not in serialized

      turn2 = await client.post(
          "/api/chat",
          json={
              "session_id": payload1["session_id"],
              "contract_id": contract_id,
              "message": "Thanks, acknowledge without calling strategist.",
          },
      )
      assert turn2.status_code == 200
      tool_names2 = [t["tool"] for t in turn2.json()["tool_results"]]
      assert "financial_strategist>compare_end_of_lease_options" not in tool_names2
  finally:
    await repo.close()


def test_nested_tool_results_buffer_is_bounded_fifo() -> None:
  """Per-invocation nested tool buffer must stay bounded and pop cleanly in FIFO order."""
  plugin = MileWiseObservabilityPlugin()
  total = _MAX_NESTED_TOOL_INVOCATIONS + 10
  for idx in range(total):
    inv_id = f"inv-{idx:04d}"
    plugin._nested_tool_results[inv_id] = [
        {"tool": "financial_strategist>compare_end_of_lease_options", "response": {"idx": idx}}
    ]
    while len(plugin._nested_tool_results) > _MAX_NESTED_TOOL_INVOCATIONS:
      plugin._nested_tool_results.popitem(last=False)

  assert len(plugin._nested_tool_results) == _MAX_NESTED_TOOL_INVOCATIONS
  assert plugin.pop_nested_tool_results(["inv-0000"]) == []
  popped = plugin.pop_nested_tool_results([f"inv-{total - 1:04d}"])
  assert popped == [
      {"tool": "financial_strategist>compare_end_of_lease_options", "response": {"idx": total - 1}}
  ]
  assert plugin.pop_nested_tool_results([f"inv-{total - 1:04d}"]) == []
