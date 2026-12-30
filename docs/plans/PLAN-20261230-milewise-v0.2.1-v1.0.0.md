# PLAN-20261230-milewise-v0.2.1-v1.0.0 — MileWise v0.2.1 Stability, HITL Hints & Performance Patch

- **Version:** `v1.0.0` (targeting `MileWise v0.2.1`)
- **Date:** `2026-12-30` (`America/Los_Angeles`)
- **Baseline:** `MileWise v0.2.0`

## Objective

Resolve four residual quality, UX, and latency findings (`R1`–`R4`) identified after `v0.2.0` independent functional and security verification while preserving strict PII scrubbing, read/write HITL boundaries, and Cloud Run parity.

## Scope & Fixes (`R1`–`R4`)

| ID | Priority | Component | Fix Summary |
| :--- | :--- | :--- | :--- |
| `R1` | `P1` | `dashboard/main.py` | • Add bounded per-session `asyncio.Lock` registry in `create_app()` covering `/api/chat` and `/api/hitl/resume`.<br>• Catch `google.adk.errors.StaleSessionError`, reload session state once and retry once (cross-instance safety).<br>• Return HTTP `409 Conflict` with `trace_id` JSON if conflict persists after retry instead of `502`. |
| `R2` | `P1` | `app/agent.py`, `dashboard/main.py` | • Add `is_raw_adk_confirmation_text()` and `format_confirmation_hint()` helpers.<br>• Replace raw ADK default confirmation strings (`FunctionResponse` / `ToolConfirmation`) with concise ASCII-only, PII-scrubbed summaries built from locked tool arguments.<br>• Filter raw ADK confirmation text out of fallback concierge chat replies. |
| `R3` | `P2` | `app/security/pii_redactor.py` | • Require horizontal whitespace and at least 4 digits inside the account identifier token in `_ACCT_RE` while maintaining linear-time ReDoS safety.<br>• Preserve redaction of real account IDs (e.g., `Account # 9988776655`, `Account #ACCT-987654`) without over-scrubbing normal prose (`not found in your account`). |
| `R4` | `P2` | `app/models/schemas.py`, `app/storage/service.py`, `app/prompts/constitution.py` | • Add `remaining_miles_allowed`, `remaining_daily_budget_miles`, and `remaining_monthly_budget_miles` deterministic fields to `MileageProjection`.<br>• Add explicit concierge Rule 2 directing remaining-miles, pace, and daily/monthly budget questions directly to `calculate_mileage_projection` (Flash), reserving `financial_strategist` strictly for multi-option end-of-lease comparisons. |

## Verification Criteria

1. Unit, security, integration, performance, and `5x2` Light/Dark Playwright E2E tests pass (`pytest -q tests/`).
2. `ruff check`, `ty check`, `terraform fmt -check -recursive && terraform validate`, and static/external hygiene checks pass with zero errors.
3. Live Vertex AI `adk eval` passes (`1/1` HITL trajectory + `5/5` golden dataset).
4. Live end-to-end functional/security verification confirms:
   - Concurrent same-session `/api/chat` requests both return `200`.
   - Zero `FunctionResponse` or `ToolConfirmation` leaks in HITL hints or replies.
   - Zero `[REDACTED_ACCOUNT]` false positives on standard prose.
   - Simple remaining/monthly budget questions complete directly via `calculate_mileage_projection` in under 15 seconds.
