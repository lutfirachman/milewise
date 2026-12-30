# MileWise v0.3.0 Release Readiness Report

**Release Date:** `2026-12-30` · **App Version:** `v0.3.0` · **Framework:** Google ADK `2.17.1` · **Status:** `READY`

---

## Executive Summary

MileWise (`v0.3.0`) promotes the independently cleared `v0.3.0rc3` release candidate (`117/118` across 5 live audit harnesses + Playwright E2E with zero blocking findings), folds in both optional Iteration 7 enhancements — **`(a)` direct explicit-parameter lease-end comparison routing** (`13.78s` direct Flash path) and **`(b)` bounded FIFO nested specialist tool attribution** (`financial_strategist>...` surfaced in top-level `tool_results`) — and refreshes all 5 Option B User Guide captures (`docs/images/01-*.png`–`05-*.png`).

| Check Suite | Command | Outcome | Notes |
| --- | --- | --- | --- |
| **Unit, Security, Perf, Invariants, Integration & E2E** | `uv run pytest -v tests/` | `75 passed, 2 skipped` (`v0.3.0`) | • Adds `tests/integration/test_v030_routing_and_nested_tools.py` (`3` cases covering direct comparison routing, nested specialist tool transparency, and bounded FIFO cleanup) plus `test_rc3_grounded_math_and_auto_recalc.py` (`3` cases) and Option B + MoM + Markdown E2E checks<br>• Skipped locally: `firestore` emulator (runs in `.github/workflows/ci.yml`) and live Vertex M0 spike (verified `2/2` separately) |
| **Static Analysis & Typing** | `uv run ruff check app dashboard evals tests && uv run ty check app dashboard evals` | Passed (`0` diagnostics) | Enforces `E/F/W/I/B/UP/RUF` rules and full static type safety |
| **Live ADK HITL Trajectory Eval** | `uv run adk eval evals/milewise_eval_agent evals/hitl_trajectory.evalset.json --config_file_path evals/hitl_eval_config.json` | `1/1 passed` (`v0.3.0`) | `tool_trajectory_avg_score = 1.0` on anomalous odometer HITL pause |
| **Live ADK Golden Suite Eval** | `uv run adk eval evals/milewise_eval_agent evals/golden_dataset.evalset.json --config_file_path evals/eval_config.json` | `5/5 passed` (`v0.3.0`) | Projection, lease-end compare, trip simulation, email draft, and prompt injection block (`tool_trajectory_avg_score = 1.0`, `final_response_match_v2 = 1.0`) |
| **Independent Robustness Audit & Live `(a)`/`(b)` Probes** | Five live multi-turn harnesses (`rc3`) + live `v0.3.0` Vertex probes | • Iteration 7 (`v0.3.0rc3`): **`117/118`** (`38/39` + `15/15` + `29/29` + `14/14` + `21/21`, `0` blockers; single diff was pre-`(a)`/`(b)` nested compare delegation)<br>• Live `v0.3.0` `(a)`/`(b)` probe: `PROBE_A` direct `compare_end_of_lease_options` in **`13.78s`**, `PROBE_B` surfaced `financial_strategist>calculate_mileage_projection` + `financial_strategist` (`38.61s`) | Resolves both non-blocking Iteration 7 audit suggestions cleanly prior to `v0.3.0` tagging |
| **Live Multimodal Vision Smoke Tests** | `extract_contract_ephemeral` & `extract_odometer_photo_ephemeral` (`gemini-3.1-pro-preview`) | `8/8` PDFs + live photo scan exact (extraction code unchanged since) | Scanned GIF form, blank & filled SEC templates, odd terms (`27`/`39`/`48` mo), zero-text raster, anti-hallucination/injection PDFs, plus live JPEG dashboard odometer extraction |
| **Playwright Multi-Viewport E2E** | `tests/e2e/test_dashboard_playwright.py` | Passed (`5×2` viewports) | `1280x800`, `1920x1080`, `2560x1440`, `3840x2160`, `390x844` in Daylight & Night Drive themes + PWA manifest/scan button + Option B subview/MoM/Markdown checks; `0` console/CSP errors, `0` horizontal overflow |
| **Terraform Infrastructure** | `terraform -chdir=terraform fmt -check -recursive && validate` | `Success! The configuration is valid.` | `restricted_org` & `public` profiles, optional `enable_internal_access`, named Native Firestore DB + 2 composite indexes, Secret Manager, Cloud Run `/health` & `/ready`, Vertex Reasoning Engine |

---

## Security & Privacy Verification Highlights

- **Fail-Closed Auth & CSRF:** `APP_ENV=production` rejects non-`google_oauth` modes or short session secrets at startup; state-changing `/api/*` and `/auth/*` routes enforce `Origin`/`Referer` matching against `PUBLIC_BASE_URL` (`403` on mismatch).
- **Strict Browser Hardening:** Responses enforce `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; manifest-src 'self'; worker-src 'self'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `textContent`-only DOM rendering (`0` XSS execution in browser E2E); `/sw.js` caches static assets only and never caches `/api/*` or `/auth/*`.
- **Multi-Tenant Isolation:** Contract, reading, void, and planned-trip queries scope strictly by `user_id`; cross-user access returns `404` across HTTP and repository contracts.
- **PII & Ephemeral Media Protection:** Ingress chat messages, structured JSON logs, and scrubbed exceptions strip VINs, emails, phone numbers, driver licenses, and card strings; OpenTelemetry enforces `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=NO_CONTENT`. Uploaded PDFs (`<= 5 MB`, `<= 25 pages`) and camera odometer photos (`<= 8 MB`, magic-byte verified) are parsed in memory and discarded immediately.
- **Artifact Hygiene:** All 5 Option B User Guide screenshots (`docs/images/01-*.png`–`05-*.png`) and `samples/synthetic_lease_contract.pdf` were scrubbed of metadata prior to commit.

---

## `v0.3.0` Resolved Scope (`(a)`/`(b)` Promotion + `rc3` Gate & Option B UI)

| ID | Area | Disposition (`v0.3.0`) |
| --- | --- | --- |
| **`(a)`** | Direct Comparison Routing | Updated `_CONCIERGE_TEMPLATE` Rule 2 (`app/prompts/constitution.py`) so explicit market value / pre-buy rate / sales tax comparisons call `compare_end_of_lease_options` directly (`13.78s`) while reserving `financial_strategist` for open-ended "should I" strategy questions |
| **`(b)`** | Nested Tool Transparency | Added bounded FIFO nested specialist tracking (`MileWiseObservabilityPlugin.pop_nested_tool_results`) surfacing `<agent_name>><tool_name>` inside `/api/chat` and `/api/hitl/resume` `tool_results` (`app/plugins/observability_plugin.py`, `dashboard/main.py`) |
| **`G-1`** | Trusted-Number Grounding | Active-turn user message, preloaded driver memory, and any non-error tool output ground matching figures cleanly (`app/security/prompt_patterns.py`, `app/plugins/policy_plugin.py`) |
| **`G-2`** | Auto-Recalc & Contract-Aware Fallback | Triggers 1-shot `calculate_mileage_projection` (with Gemini 3's explicit `thought_signature` bypass) on ungrounded active-contract replies; uses `FALLBACK_UNGROUNDED_MATH_ACTIVE_CONTRACT_MESSAGE`; reinforces follow-up/strategy tools in `app/prompts/constitution.py` |
| **`UI-1`** | Option B Split Workspace | Compact 4-KPI cockpit strip + tabbed left analytics (`Pace & MoM Chart`, `Ledger & Trips`, `Buyout & What-If`) + collapsible right Copilot rail (`#copilot-toggle-btn`) |
| **`UI-2`** | Interactive MoM & Burn-Down Chart | `Month-over-Month` bars w/ 3-mo rolling avg, linear monthly cap, `6M`/`12M`/`All` range controls, and hover/focus tooltips (`Driven`, `Budget`, `MoM delta`, `Odometer`, `Note`), plus crosshair scrubbing on `Cumulative Burn-Down` |
| **`UI-3`** | Formatted Markdown Concierge | Safe pure-DOM `renderMarkdownInto()` for headings, lists, code, blockquotes, and comparison tables (zero `innerHTML`, zero XSS) |

---

## `v0.3.0rc2` Resolved Review Findings

| ID | Area | Disposition (`v0.3.0rc2`) |
| --- | --- | --- |
| **`P1-a`** | Injection Screen Bypass | Server-injected memory is identified by object identity; reserved delimiters are stripped from user input |
| **`P1-b`** | Memory Sanitizing | Driver-authored turns only are stored and replayed; delimiters stripped; override lines and lines quoting mileage or cost figures dropped |
| **`P2-a`** | First-Message Session Race | Later sends wait for the session id created by the first message |
| **`P2-b`** | Documentation | Guide, in-app guide, README, spec (`1.3.0`), and design doc describe expiry, queued turns, and memory; approval-card capture retaken |
| **`P2-c`** | Tool-Grounded Math Scope | Gate re-arms every turn; a HITL resume counts as the same turn |
| **`P3`** | Cleanups | Expiry text rendered from server data; memory preload span wraps the lookup |

Deferred: a memory-recall `adk eval` case (static eval sets cannot seed a prior conversation). Annotated git tag `v0.3.0` promoted cleanly.

---

## `v0.3.0rc1` Resolved Items (`B1`–`B3` & Curriculum Upgrades)

| ID | Area | Disposition (`v0.3.0rc1`) |
| --- | --- | --- |
| **`B1`** | Pending Confirmation Scoping & Auto-Expiry | Resolved via `filter_active_pending_confirmations()` (`10` user turns / `24h` auto-expiry + `expires_at` UI guidance) and turn-scoped `/api/chat` + `/api/hitl/resume` fallback replies |
| **`B2`** | Anomaly Hint Formatting | Resolved via thousands-separated `{reading_miles:,} mi` formatting in `record_odometer_reading` confirmation hints |
| **`B3`** | Queued Turn UX | Resolved via non-blocking `inFlightTurns` queue rendering `Active:` / `Queued (#N):` indicators in `#chat-typing-list` |
| **`M-1`** | Proactive Sanitized Memory Recall | Resolved via `SafePreloadMemoryTool` (`1.5s` timeout, PII redaction, injection filtering, OTel child span, post-tool continuation skip) |
| **`M-2`** | Live Spec Alignment | Resolved by syncing `specs/milewise-spec.md` (`1.2.0`) and `tests/invariants/test_tool_docstrings.py` |
