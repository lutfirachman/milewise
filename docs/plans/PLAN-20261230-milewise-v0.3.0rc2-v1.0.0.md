# PLAN-20261230-milewise-v0.3.0rc2-v1.0.0 — MileWise v0.3.0rc2 (Pre-Promotion Review Fixes)

- **Version:** `v1.0.0` (targeting `MileWise v0.3.0rc2`)
- **Date:** `2026-12-30` (`America/Los_Angeles`)
- **Baseline:** `MileWise v0.3.0rc1`

## Objective

Close the findings from the pre-promotion review of `v0.3.0rc1` so the next candidate can be promoted to `v0.3.0`. Two findings were introduced by the `v0.3.0rc1` memory-recall and queued-turn changes; the rest tighten existing behaviour and documentation.

## Scope

| ID | Area | Component(s) | Change Summary |
| :--- | :--- | :--- | :--- |
| **`P1-a`** | Injection screen | `app/plugins/policy_plugin.py`, `dashboard/main.py` | • Identify server-injected memory by object identity instead of text.<br>• Strip reserved `<PAST_CONVERSATIONS>` delimiters from user input. |
| **`P1-b`** | Memory sanitizing | `app/plugins/memory_plugin.py`, `app/security/prompt_patterns.py` | • Replay and store driver-authored turns only.<br>• Strip delimiters; drop override lines and lines quoting mileage or cost figures.<br>• Share one pattern list between policy and memory plugins. |
| **`P2-a`** | First-message race | `dashboard/static/app.js` | • Later sends wait for the session id created by the first message. |
| **`P2-b`** | Documentation | User guide, in-app guide, `README.md`, spec, design doc | • Describe approval expiry, queued turns, and cross-session memory.<br>• Retake the approval-card capture. |
| **`P2-c`** | Tool-grounded math | `app/plugins/policy_plugin.py` | • Re-arm the gate every turn by tracking the grounding invocation id; a HITL resume counts as the same turn. |
| **`P3`** | Cleanups | `app/agent.py`, `dashboard/static/app.js`, `app/plugins/memory_plugin.py` | • Expiry text rendered from server data (`expires_in_turns`, `expires_at`).<br>• Memory preload span wraps the lookup and records its outcome. |

## Deferred

- **Memory-recall eval case:** `adk eval` runs each case in a fresh process-local memory store, so a static eval set cannot seed a prior conversation. Recall is covered by integration and security tests instead.
- **Git tag:** `v0.3.0` is tagged at promotion, not on a release candidate.

## Known Limits

- The injection patterns are a deterministic floor. Paraphrased attacks can evade any fixed pattern list, so the design relies on confirmation gates, per-turn tool-grounded math, and delimiter neutralisation as the structural controls.
- With per-turn grounding, a follow-up that restates an earlier figure without recalculating receives the calculator-required fallback.

## Verification Criteria

1. `uv run pytest -q tests/` passes, including the new `tests/security/test_rc2_memory_and_policy_hardening.py` and the rapid-first-message Playwright case.
2. `ruff check`, `ty check`, `terraform validate`, and static/external hygiene checks pass with `0` errors.
3. Live Vertex AI `adk eval` (`1/1` HITL + `5/5` golden) passes.
4. Independent robustness harnesses pass against the candidate, with added cases for `P1-a`, `P1-b`, `P2-a`, and `P2-c`.
