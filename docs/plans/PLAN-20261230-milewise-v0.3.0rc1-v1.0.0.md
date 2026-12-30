# PLAN-20261230-milewise-v0.3.0rc1-v1.0.0 — MileWise v0.3.0rc1 (`B1`–`B3` & Curriculum Alignment)

- **Version:** `v1.0.0` (targeting `MileWise v0.3.0rc1`)
- **Date:** `2026-12-30` (`America/Los_Angeles`)
- **Baseline:** `MileWise v0.2.1` (`97/97` Audit Iteration 4 signed off)

## Objective

Implement the non-blocking `v0.3` backlog (`B1`–`B3`) together with two FDE L200 curriculum-aligned upgrades (`M-1` proactive sanitized cross-session memory recall and `M-2` live specification sync) as `v0.3.0rc1` without mutating the `v0.2.1` baseline.

## Scope & Architecture Alignment

| ID | Category | Component(s) | Change Summary |
| :--- | :--- | :--- | :--- |
| **`B1`** | HITL Lifecycle | `app/agent.py`, `dashboard/main.py`, `dashboard/static/app.js` | • Add `filter_active_pending_confirmations()` with configurable `10`-turn and `24h` auto-expiry plus `expires_at` ISO metadata.<br>• Scope `/api/chat` and `/api/hitl/resume` fallback replies strictly to confirmations emitted during the active turn while returning all active unexpired approval cards.<br>• Return explicit expiry/resolution `409 Conflict` wording on resume and show expiry guidance on UI cards. |
| **`B2`** | Formatting | `app/tools/lease_tools.py` | • Format anomalous mileage hint with thousands separators (`{reading_miles:,} mi`) for consistency across all 4 gated tools. |
| **`B3`** | Concurrent UI UX | `dashboard/static/{index.html,app.js,styles.css}` | • Replace single boolean `sendBtn.disabled` toggle with a per-queued-turn `inFlightTurns` indicator (`Active:` / `Queued (#N):`) shared cleanly across chat turns and HITL resume requests. |
| **`M-1`** | Context & Memory | `app/plugins/{memory_plugin,policy_plugin,__init__}.py`, `app/agent.py` | • Add `SafePreloadMemoryTool(BaseTool)` (`1.5s` timeout, max `8` entries / `2,000` chars) to proactively preload prior-session memories on fresh user turns while skipping post-tool continuations.<br>• Filter prompt-injection phrases and scrub PII via `PiiRedactor` before transient `<PAST_CONVERSATIONS>` injection; emit structured JSON + OTel child span.<br>• Exclude transient `<PAST_CONVERSATIONS>` content blocks from user-turn inspection in `MileWisePolicyPlugin.before_model_callback`. |
| **`M-2`** | SDD Alignment | `specs/milewise-spec.md`, `tests/invariants/test_tool_docstrings.py` | • Sync `specs/milewise-spec.md` (`1.2.0`) with current thresholds (`14d` pace floor, `12` max LLM calls, `90s` timeout, `8 MB` photo cap, `10`-turn / `24h` pending expiry, `1.5s` memory preload timeout) and updated BDD scenarios.<br>• Update docstring header count (`11` tools) in `test_tool_docstrings.py`. |

## AgentOps Rubric Review (95-Point Targets)

1. **Tool & Interface (`20/20`):** `11` typed ADK tools + `AgentTool`s + `SafePreloadMemoryTool`, complete Google docstrings, comma-formatted HITL hints, and guided error envelopes.
2. **Context & Memory (`20/20`):** Hybrid proactive (`SafePreloadMemoryTool` bounded pre-turn recall) + async turn write (`MileWiseMemoryPlugin.after_run_callback` with PII scrubbing & injection filtering), `EventsCompactionConfig(5, 1)`, and per-turn `InstructionProvider`.
3. **Orchestration (`20/20`):** Flash root + isolated Pro `AgentTool(mode="task")` specialists, `max_llm_calls=12`, per-session `asyncio.Lock` + `StaleSessionError` retry/`409`, and turn-scoped auto-expiring HITL approvals.
4. **Observability (`20/20`):** Structured JSON intent/outcome/memory events (`hash_user_id`), OTel `NO_CONTENT`, and ingress/telemetry PII redaction.
5. **Infra & CI/CD (`15/15`):** Immutable semantic tags (`0.3.0rc1`), `uv.lock` public-PyPI freeze, Terraform `restricted_org`/`public`/IAP Bastion profiles, Playwright `5x2` Light/Dark E2E, and live `adk eval`.

## Verification Criteria

1. `uv run pytest -q tests/` passes including `B1`–`B3`, `M-1`, and `5x2` Light/Dark Playwright E2E.
2. `ruff check`, `ty check`, `terraform validate`, and static/external hygiene checks pass with `0` errors.
3. Live Vertex AI `adk eval` (`1/1` HITL + `5/5` golden) and all 4 live robustness harnesses pass.
4. Cloud Run `:v0.3.0rc1`, GitHub CI (`3/3`), and release docs deploy cleanly.
