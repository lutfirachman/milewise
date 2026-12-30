# MileWise v0.2.0 Release Plan: Functional Audit Hardening, PWA & Camera Odometer Scan

**Plan Version:** `1.0.0` · **Date:** `2026-12-30` · **Target App Version:** `v0.2.0` · **Baseline:** `PLAN-20261229-milewise-design-doc-v1.3.0.md`

---

## 1. Scope & Self-Audit Constraints

This release folds all `P0`/`P1`/`P2` functional audit findings, Cloud Run OTel auth hardening, and the `v0.2.0` mobile PWA + ephemeral camera odometer scan into `MileWise`:

- **ADK `2.17.1` `AgentTool` Topology (`P0-1`):** Specialists wrapped inside `AgentTool(agent=..., include_plugins=True)` use `mode="task"`, `disallow_transfer_to_parent=True`, and `disallow_transfer_to_peers=True`, while `milewise_concierge` runs with `sub_agents=[]` so `transfer_to_agent` loops cannot occur.
- **Bounded Execution & Dynamic Instructions (`P0-1`, `P1-8`, `P1-9`):** Chat and HITL resume invoke `Runner.run_async(..., run_config=RunConfig(max_llm_calls=12))` inside `asyncio.wait_for(..., timeout=90.0)` returning structured JSON `504`/`502` with `trace_id`, and agents use per-turn callable `InstructionProvider`s so `TODAY_DATE` updates automatically across midnight.
- **Deterministic Date Injection (`P1-4`):** `LedgerService` accepts an injectable `today_provider` (production defaults to `today_for_tz(default_timezone)` while worked-example tests/evals inject fixed evaluation dates explicitly).
- **Multi-Turn Pending Confirmation Safety (`P0-5`):** Deduplicate identical pending gates by `(tool_name, canonical_args)` and block duplicate gated tool emissions in `MileWisePolicyPlugin.before_tool_callback` without wiping unrelated unapproved cards across read-only follow-up turns.
- **Zero-Storage Ephemeral Media (`v0.2.0`):** Installable PWA shell (`manifest.json`, `icon.svg`, static-only `sw.js` that never caches `/api/*` or `/auth/*`) + `POST /api/readings/extract-photo` using magic-byte validation (`<= 8 MB`) and throwaway `gemini-3.1-pro-preview` vision extraction before discarding image bytes immediately.

---

## 2. Milestones & File Change Matrix

| Milestone | Scope | Files Modified / Added | Exit Gate |
| --- | --- | --- | --- |
| **M0** | Release plan & version bump (`0.2.0`) | • `docs/plans/PLAN-20261230-milewise-v0.2.0-v1.0.0.md`<br>• `app/version.py` | Version `0.2.0` across `/health`, UI badge, and docs |
| **M1** | Domain math, schemas, 11 tools, `AgentTool` topology, `InstructionProvider`, `PolicyPlugin`, camera validator & OTel ADC auth | • `app/models/schemas.py`<br>• `app/storage/service.py`<br>• `app/tools/lease_tools.py`<br>• `app/prompts/{constitution,__init__}.py`<br>• `app/plugins/policy_plugin.py`<br>• `app/agent.py`<br>• `app/security/image_validator.py` *(new)*<br>• `app/observability/tracing.py`<br>• `terraform/{apis,iam}.tf` | • `P0-1..5`, `P1-1..9`, `P2-1..3` unit tests<br>• `ruff`, `ty`, `terraform validate` |
| **M2** | FastAPI `RunConfig`/`timeout`/`ok` HITL errors, `/api/readings/extract-photo`, PWA shell, quick photo scan & UI toast fixes | • `dashboard/main.py`<br>• `dashboard/static/{manifest.json,icon.svg,sw.js}` *(new)*<br>• `dashboard/static/{index.html,app.js,styles.css}` | • Integration & security tests<br>• CSP / zero-overflow `5×2` Playwright E2E |
| **M3** | Regression tests, eval fixture alignment & docs (`CHANGELOG.md`, `README.md`, User Guide, release report) | • `tests/unit/test_v020_audit_regressions.py` *(new)*<br>• `tests/integration/test_v020_chat_hitl_and_photo.py` *(new)*<br>• `tests/{conftest.py,invariants/*,security/*,unit/*,integration/*,e2e/*}`<br>• `evals/milewise_eval_agent/agent.py`<br>• `CHANGELOG.md`, `README.md`, `docs/*` | • `pytest -q tests/` green<br>• Strict AST & static audit clean<br>• `DENYLIST_CLEAN` |
| **M4** | Live Vertex verification & dual audit harness re-runs | • Run `adk eval` (`6/6`), live odometer photo smoke test, and both live robustness audit harnesses | `100%` pass on all previously failing live audit probes |
| **M5** | Cloud Run build & rollout, CI verification & repo sync | • Cloud Run `:v0.2.0` (`milewise-dashboard`)<br>• GitHub `main` (`CI 3/3`) & documentation sync | Live `/health` `0.2.0`, `/ready` `200`, zero OTel `403`, CI green |

---

## 3. Finding-to-Fix Mapping

| ID | Summary | Implementation Detail |
| --- | --- | --- |
| **`P0-1`** | Infinite `transfer_to_agent` loop | Wrap specialists as `AgentTool(mode="task", disallow_transfer_to_parent=True, disallow_transfer_to_peers=True)`, `sub_agents=[]`, `RunConfig(max_llm_calls=12)`, `asyncio.wait_for(..., 90s)` -> `504` |
| **`P0-2`** | Short-span trailing pace collapse | Deduplicate same-date readings (`max`), require `>= 14d` span in 30d window else 90d (`>= 14d`) else contract start baseline, clamp `>= 0.0` |
| **`P0-3`** | Void via chat fails post-approval | Add `list_recent_readings`, resolve `"latest"` / `"last"` / `"most_recent"` alias server-side, pre-validate contract + target exists BEFORE `request_confirmation` |
| **`P0-4`** | HITL resume false success toast | Inspect `tool_results` in `/api/hitl/resume` for `status in {"error", "rejected"}` when `confirmed=True`, return `ok: false` + `error`, display error toast in `app.js` |
| **`P0-5`** | Runaway duplicate confirmations | Dedupe unresolved approvals by `(tool, args)` hash in `_list_session_pending()`, block duplicate pending gates in `PolicyPlugin.before_tool_callback`, add prompt rule |
| **`P1-1` / `P1-2`** | Null `contract_id` & last reading lookup | Add `list_my_contracts` + `list_recent_readings`; auto-default single contract or inject multi-contract summary into chat context |
| **`P1-3`..`P1-9`** | Bare confirmation copy, date bounds, ICS UID, stale `TODAY_DATE`, `502` | Summarize pending tools in fallback reply; reject `reading_date > today + 1d`; validate `today <= planned_date <= end_date`; validate `duration_months` vs date span (`<= 1.5 mo`); dot-separated `.ics` `UID`; dynamic callable `InstructionProvider`; `try/except` JSON `502` + `trace_id` |
| **`P2-1`..`P2-3`** | Future-start clamp, duplicate same-day tap, used-car odometer | Clamp `as_of_date` to `[start_date, end_date]` (`elapsed >= 0`, `remaining <= total`); idempotent same-date same-miles check-in (`200`); raise `start_odometer` cap to `999_999` |
| **`D1` (`v0.1.0`)** | Cloud Run OTel `403` span noise | Pass ADC `AuthorizedSession` to `OTLPSpanExporter` + enable `telemetry.googleapis.com` & grant `roles/telemetry.writer` in Terraform |
