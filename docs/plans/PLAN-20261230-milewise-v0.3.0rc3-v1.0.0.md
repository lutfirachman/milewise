# PLAN-20261230-milewise-v0.3.0rc3-v1.0.0 — MileWise v0.3.0rc3 (Per-Turn Policy Gate & Option B UI Revamp)

- **Version:** `v1.0.0` (targeting `MileWise v0.3.0rc3`)
- **Date:** `2026-12-30` (`America/Los_Angeles`)
- **Baseline:** `MileWise v0.3.0rc2`

## Objective

Combine the `rc3` per-turn grounded-math policy fix (closing the `rc2` audit findings) with the **Option B (Split Telemetry + Persistent Collapsible Copilot)** UI revamp featuring pure-DOM formatted Markdown chat responses and a hoverable Month-over-Month + Cumulative Burn-Down chart.

## Scope

| ID | Area | Component(s) | Change Summary |
| :--- | :--- | :--- | :--- |
| **`G-1`** | Trusted-Number Grounding | `app/security/prompt_patterns.py`, `app/plugins/policy_plugin.py` | • Treat numeric tokens appearing in this turn's user message, preloaded driver memory, and any non-error tool output (including `add_planned_trip`, `record_odometer_reading`, and `list_my_contracts`) as grounded for the active invocation.<br>• Preserve per-turn isolation so prior assistant turns never leak forward. |
| **`G-2`** | Auto-Recalc & Fallback | `app/plugins/policy_plugin.py`, `app/prompts/constitution.py` | • On an ungrounded financial claim when `active_contract_id` is set, trigger a 1-shot `calculate_mileage_projection` call (with Gemini 3's explicit `thought_signature` bypass) instead of refusing.<br>• Use `FALLBACK_UNGROUNDED_MATH_ACTIVE_CONTRACT_MESSAGE` when an active contract fails grounding.<br>• Reinforce follow-up, summary, and strategy tool calls in `_CONCIERGE_TEMPLATE` Rule 1. |
| **`UI-1`** | Option B Layout & Subviews | `dashboard/static/{index.html,styles.css,app.js}` | • Reorganize Overview into a compact 4-KPI telemetry cockpit, tabbed workspace (`Pace & MoM Chart`, `Ledger & Trips`, `Buyout & What-If`), and a collapsible Copilot rail (`#copilot-toggle-btn`). |
| **`UI-2`** | Hoverable MoM & Burn-Down Chart | `dashboard/static/{index.html,styles.css,app.js}` | • Add dynamic `Month-over-Month` bar view with 3-month rolling average, monthly linear budget line, `6M`/`12M`/`All` range filters, and pointer-following hover/focus tooltips (`Driven`, `Budget`, `MoM delta`, `Odometer`, `Note`).<br>• Keep `Cumulative Burn-Down` with interactive crosshair scrubbing. |
| **`UI-3`** | Safe Markdown Concierge | `dashboard/static/{styles.css,app.js}` | • Replace plain text chat bubbles with pure-DOM `renderMarkdownInto()` rendering headings, bullet/numbered lists, code, blockquotes, and lease-comparison pipe tables (`textContent` / `createElement` only, zero HTML injection). |

## Verification Criteria

1. `uv run pytest -q tests/` passes including [`test_rc3_grounded_math_and_auto_recalc.py`](../../tests/security/test_rc3_grounded_math_and_auto_recalc.py) and updated Option B + Markdown + MoM Playwright E2E checks across `5×2` viewports/themes.
2. `ruff check`, `ty check`, `terraform validate`, and external/static hygiene checks pass with `0` errors.
3. Live Vertex AI `adk eval` (`1/1` HITL + `5/5` golden) and independent robustness audit harnesses pass cleanly on `v0.3.0rc3` before promotion to `v0.3.0`.
