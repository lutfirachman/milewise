# Changelog

All notable changes to **MileWise** are documented in this file.

---

## `[0.3.0]` — `2026-12-30`

### Added
- **Direct Explicit Lease-End Comparison Routing (`a`):** Updated `_CONCIERGE_TEMPLATE` Rule 2 (`app/prompts/constitution.py`) so explicit market-value / pre-buy rate / sales-tax comparisons invoke `compare_end_of_lease_options` directly (~13s) while reserving `financial_strategist` for open-ended "should I" strategy questions.
- **Nested Specialist Tool Transparency (`b`):** Added bounded FIFO nested tool attribution (`MileWiseObservabilityPlugin.pop_nested_tool_results`) surfaced as `<agent_name>><tool_name>` inside `/api/chat` and `/api/hitl/resume` `tool_results` (`app/plugins/observability_plugin.py`, `dashboard/main.py`).
- **Option B User Guide Refresh:** Updated all 5 User Guide captures (`docs/images/01-*.png`–`05-*.png`), in-app guide steps, and documentation to `v0.3.0`.

## `[0.3.0rc3]` — `2026-12-30`

### Changed
- **Trusted-Number Grounding & 1-Shot Auto-Recalc:** `MileWisePolicyPlugin` now treats numbers appearing in the active turn's user input, preloaded driver memory, and any non-error tool result as grounded (`app/security/prompt_patterns.py`, `app/plugins/policy_plugin.py`), triggers a 1-shot `calculate_mileage_projection` recalculation on ungrounded active-contract replies before falling back (`FALLBACK_UNGROUNDED_MATH_ACTIVE_CONTRACT_MESSAGE`), and reinforces follow-up/strategy tool invocation in `app/prompts/constitution.py`.
- **Option B Split Workspace UI:** Overview now opens cleanly with a compact 4-KPI telemetry strip, tabbed left views (`Pace & MoM Chart`, `Ledger & Trips`, `Buyout & What-If`), a docked Quick Check-In bar, and a persistent collapsible Copilot rail (`#copilot-toggle-btn`).
- **Interactive Month-over-Month & Burn-Down Chart:** Added a dynamic `Month-over-Month` bar view with 3-month rolling average, monthly budget line, `6M`/`12M`/`All` range controls, and hover/focus tooltips alongside interactive crosshair scrubbing on `Cumulative Burn-Down`.
- **Formatted Markdown Concierge Replies:** Concierge messages render headings, lists, bold/code emphasis, and comparison tables safely using pure DOM construction (`renderMarkdownInto`), plus a grounded-tool badge.

---

## `[0.3.0rc2]` — `2026-12-30`

### Security
- **Injection Screen Bypass Closed:** `MileWisePolicyPlugin.before_model_callback` no longer skips any user message containing `<PAST_CONVERSATIONS>`. Server-injected memory is now recognised by object identity, and `/api/chat` strips the reserved delimiters from user input (`422` when nothing else remains).
- **Stricter Memory Sanitizing:** `SafePreloadMemoryTool` now replays driver-authored memories only, strips delimiters from recalled text, and drops lines that match an override pattern or quote a mileage or cost figure. `MileWiseMemoryPlugin` stores driver turns only and never stores override attempts.
- **Shared Pattern Module:** Policy and memory plugins share one pattern list in `app/security/prompt_patterns.py`, which now also catches common paraphrases (`ignore your earlier instructions`, `disregard the above rules`).

### Changed
- **Per-Turn Tool-Grounded Math Gate:** The gate now tracks the invocation that ran a calculator (`milewise:calc_invocation_id`) instead of a session-wide flag, so every new turn must run a calculator before quoting mileage or cost figures. A HITL resume of the same turn stays grounded.
- **Approval Expiry Text From Server Data:** Pending confirmations carry `expires_in_turns` alongside `expires_at`, and the card renders both instead of a fixed string.
- **Memory Preload Span Covers the Search:** `milewise.memory.preload` now wraps the memory lookup and records `memory.outcome` (`ok`, `empty`, `failed`).

### Fixed
- **First-Message Session Race:** Rapid messages sent before the first reply now wait for the first session id instead of creating separate conversations (`dashboard/static/app.js`).

### Docs
- User guide, in-app guide, README, spec (`1.3.0`), and design doc now describe approval expiry, queued turns, and cross-session memory.

---

## `[0.3.0rc1]` — `2026-12-30`

### Added
- **Turn-Scoped & Auto-Expiring Pending Confirmations (`B1`):** Added `filter_active_pending_confirmations()` (`app/agent.py`) with configurable `10`-turn and `24h` expiry plus `expires_at` ISO metadata; scoped `/api/chat` and `/api/hitl/resume` fallback replies strictly to confirmations emitted on the active turn while preserving all active approval cards (`dashboard/main.py`, `dashboard/static/app.js`).
- **Per-Queued-Turn Chat Typing UX (`B3`):** Added `inFlightTurns` queue state (`Active:` / `Queued (#N):`) shared across chat prompts and HITL confirmation resumes (`dashboard/static/{index.html,app.js,styles.css}`).
- **Proactive Sanitized Cross-Session Memory Recall (`M-1`):** Added `SafePreloadMemoryTool(BaseTool)` (`app/plugins/memory_plugin.py`, attached in `app/agent.py`) with a `1.5s` timeout, max `8` entries / `2,000` chars, PII redaction, injection filtering, and child OTel span instrumentation on fresh user turns only (`MileWisePolicyPlugin` excludes transient `<PAST_CONVERSATIONS>` blocks).
- **Spec Synchronization (`M-2`):** Updated `specs/milewise-spec.md` (`1.2.0`) with current production thresholds and BDD scenarios (`62 passed, 2 skipped` total).

### Fixed
- **Anomaly Hint Mileage Formatting (`B2`):** Formatted anomalous odometer confirmation hints with thousands separators (e.g., `95,510 mi` in `app/tools/lease_tools.py`).

---

## `[0.2.1]` — `2026-12-30`

### Fixed
- **Session Concurrency & Conflict Handling (`R1`):** Added a bounded per-session `asyncio.Lock` registry in `create_app()` covering `/api/chat` and `/api/hitl/resume`, caught `google.adk.errors.StaleSessionError` with one automatic session-reload retry for cross-instance safety, and returned `HTTP 409 Conflict` JSON with `trace_id` (instead of `502`) if conflict persists.
- **Human-Readable HITL Confirmation Hints (`R2`):** Added `is_raw_adk_confirmation_text()` and `format_confirmation_hint()` in `app/agent.py` and filtered raw ADK internal strings (`FunctionResponse` / `ToolConfirmation`) out of `pending_confirmations` hints and fallback chat replies in `dashboard/main.py`.
- **PII Redactor Account Precision (`R3`):** Tightened `_ACCT_RE` in `app/security/pii_redactor.py` to require horizontal whitespace and at least `4` digits inside account tokens, preserving normal prose (e.g., `"not found in your account"`) while continuing to redact real account IDs in linear time.
- **Direct Flash Mileage Budget Routing (`R4`):** Added deterministic `remaining_miles_allowed`, `remaining_daily_budget_miles`, and `remaining_monthly_budget_miles` fields to `MileageProjection` (`app/models/schemas.py`, `app/storage/service.py`) and explicit concierge Rule 2 (`app/prompts/constitution.py`) routing simple remaining/monthly budget questions directly to `calculate_mileage_projection` (cutting latency from `36-38s` down to `7.0-8.7s`), reserving `financial_strategist` strictly for multi-option end-of-lease comparisons.
- **Regression Coverage:** Added unit, security, and integration tests covering `R1`–`R4` (`60 passed, 2 skipped`).

---

## `[0.2.0]` — `2026-12-30`

### Added
- **Installable PWA Shell (`dashboard/static/`):** Added `manifest.json`, vector `icon.svg`, static-only `sw.js` (strictly excludes `/api/*`, `/auth/*`, and `/`), and strict CSP `manifest-src` / `worker-src` headers.
- **Ephemeral Camera Odometer Photo Scan (`POST /api/readings/extract-photo`):** Added Quick Check-In **Scan Photo** (`capture="environment"`), magic-byte validation (`JPEG`/`PNG`/`WebP`/`HEIC`, `<= 8 MB` in `app/security/image_validator.py`), in-memory `gemini-3.1-pro-preview` odometer vision extraction with km-to-miles normalization, and explicit Check-In confirmation before writing.
- **Two Read-Only Concierge Discovery Tools (`app/tools/lease_tools.py`):** Added `list_my_contracts` and `list_recent_readings` (expanding the toolset from 9 to 11 tools) so chat handles multi-lease comparisons, missing `contract_id`, and latest odometer lookups accurately.
- **Phone Reachability Guide:** Documented `deploy_profile = "public"` + Google OAuth `ALLOWED_EMAILS` setup in `README.md` and `GUIDE-20261230-milewise-user-guide-v1.0.0.md`.
- **Regression Suites:** Added `tests/unit/test_v020_audit_regressions.py` and `tests/integration/test_v020_chat_hitl_and_photo.py` (`57 passed, 2 skipped` total).

### Fixed
- **Prevented `transfer_to_agent` Infinite Loops (`P0-1`, `P1-9`):** Wrapped `contract_extractor` and `financial_strategist` (`mode="task"`, `disallow_transfer_to_parent=True`, `disallow_transfer_to_peers=True`) inside `AgentTool(include_plugins=True)` (`sub_agents=[]`), enforced `RunConfig(max_llm_calls=12)`, wrapped chat/resume runs in `asyncio.wait_for(..., 90s)` returning JSON `504`, and caught unexpected runner exceptions cleanly as JSON `502` + `trace_id`.
- **Fixed Short-Span Trailing Pace Collapse (`P0-2`):** Deduplicated same-date readings (`max`), enforced a minimum `14`-day span in `30d`/`90d` windows before falling back to contract-start baseline, and clamped pace `>= 0`.
- **Fixed Chat Void & HITL Error Surfacing (`P0-3`..`P0-5`, `P1-3`):** Resolved `"latest"` aliases and pre-validated target readings inside `void_or_correct_odometer_reading` *before* `request_confirmation`; surfaced `ok: false` + real error toasts in `/api/hitl/resume` & UI; deduplicated pending confirmations by `(tool, args)` hash; blocked duplicate pending gate emissions in `MileWisePolicyPlugin.before_tool_callback`; summarized pending actions cleanly when model text is empty; allowed `draft_lessor_or_calendar_action` invocations through `PolicyPlugin` cleanly.
- **Hardened Domain Validation & Context (`P1-1`, `P1-4`..`P1-8`, `P2-1`..`P2-3`):** Rejected future odometer readings (`> today + 1d`), flagged backdated readings exceeding subsequent checkpoints, enforced `today <= planned_date <= end_date` for trips, cross-checked `duration_months` against date span, removed `@` from `.ics` `UID` so PII redaction leaves it intact, switched prompts to per-turn callable `InstructionProvider`s, clamped future-start projections to `[start_date, end_date]`, made exact same-day/miles re-submissions idempotent (`HTTP 200`), and raised `start_odometer` limit to `999,999`.
- **Cloud Trace OTLP Auth (`D1`):** Attached ADC `AuthorizedSession` credentials to `OTLPSpanExporter` alongside `telemetry.googleapis.com` API enablement and `roles/telemetry.writer` IAM in Terraform.

---

## `[0.1.0]` — `2026-12-30`

- Initial MileWise release featuring ADK `2.17.1` multi-agent concierge, 9 typed tools, 4 anomaly detectors, immutable void/correction audit trail, responsive Daylight/Night Drive cockpit UI, Google OAuth 2.0/OIDC + Origin CSRF + CSP, ephemeral multimodal lease PDF extraction, Playwright `5×2` Light/Dark E2E, Terraform IaC (`restricted_org`, `public`, optional Shielded IAP Bastion + Regional Internal ALB), and GitHub Actions CI.
