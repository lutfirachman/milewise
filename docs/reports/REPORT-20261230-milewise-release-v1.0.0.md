# MileWise v0.3.0rc2 Release Readiness Report

**Release Date:** `2026-12-30` · **App Version:** `v0.3.0rc2` · **Framework:** Google ADK `2.17.1` · **Status:** `IN_VERIFICATION`

---

## Executive Summary

MileWise (`v0.3.0rc2`) closes the findings from the pre-promotion review of `v0.3.0rc1`: an injection-screen bypass and weak sanitizing in the new memory recall, a first-message session race in the queued-turn UI, a session-wide tool-grounded math gate, and documentation gaps. `v0.3.0rc1` itself delivered the `B1`–`B3` backlog plus `M-1` memory recall and `M-2` spec sync.

The independent robustness audit has not yet run against `v0.3.0rc2`, and `v0.3.0rc2` is not yet deployed. Rows below state which candidate each result belongs to.

---

## Verification Matrix

| Check Suite | Command | Outcome | Notes |
| --- | --- | --- | --- |
| **Unit, Security, Perf, Invariants, Integration & E2E** | `uv run pytest -v tests/` | `69 passed, 2 skipped` (`v0.3.0rc2`) | • Adds `tests/security/test_rc2_memory_and_policy_hardening.py` (`7` cases) and a rapid-first-message Playwright case<br>• Covers `B1`–`B3`, `M-1`, `R1`–`R4`, and `P0`–`P2` regressions, `11`-tool HITL guards, PWA `/sw.js` & `/manifest.json`, ephemeral camera photo scan, HTML/prompt anti-hardcoding invariants, and `5×2` Light/Dark E2E (`#chat-typing-list` queue)<br>• Skipped locally: `firestore` emulator (runs in `.github/workflows/ci.yml`) and live Vertex M0 spike (verified `2/2` separately) |
| **Static Analysis & Typing** | `uv run ruff check app dashboard evals tests && uv run ty check app dashboard evals` | Passed (`0` diagnostics) | Enforces `E/F/W/I/B/UP/RUF` rules and full static type safety |
| **Live ADK HITL Trajectory Eval** | `uv run adk eval evals/milewise_eval_agent evals/hitl_trajectory.evalset.json --config_file_path evals/hitl_eval_config.json` | `1/1 passed` (`v0.3.0rc2`) | `tool_trajectory_avg_score = 1.0` on anomalous odometer HITL pause |
| **Live ADK Golden Suite Eval** | `uv run adk eval evals/milewise_eval_agent evals/golden_dataset.evalset.json --config_file_path evals/eval_config.json` | `5/5 passed` (`v0.3.0rc2`) | Projection, lease-end compare, trip simulation, email draft, and prompt injection block |
| **Live Functional Robustness Audit** | Four live FastAPI + Gemini multi-turn harnesses | `v0.3.0rc1`: `97/97` (`39/39` + `15/15` + `29/29` + `14/14`)<br>`v0.3.0rc2`: pending | • `v0.3.0rc1` run verified `B1` turn-scoped fallback replies, `B2` comma formatting, `M-1` memory preload, and `R1` concurrent turns<br>• `v0.3.0rc2` run must add cases for the injection-screen bypass, memory sanitizing, first-message race, and per-turn math gate |
| **Live Multimodal Vision Smoke Tests** | `extract_contract_ephemeral` & `extract_odometer_photo_ephemeral` (`gemini-3.1-pro-preview`) | `8/8` PDFs + live photo scan exact (last run before `v0.3.0rc1`; extraction code unchanged since) | Scanned GIF form, blank & filled SEC templates, odd terms (`27`/`39`/`48` mo), zero-text raster, anti-hallucination/injection PDFs, plus live JPEG dashboard odometer extraction |
| **Playwright Multi-Viewport E2E** | `tests/e2e/test_dashboard_playwright.py` | Passed (`5×2` viewports) | `1280x800`, `1920x1080`, `2560x1440`, `3840x2160`, `390x844` in Daylight & Night Drive themes + PWA manifest/scan button checks; `0` console/CSP errors, `0` horizontal overflow |
| **Terraform Infrastructure** | `terraform -chdir=terraform fmt -check -recursive && validate` | `Success! The configuration is valid.` | `restricted_org` & `public` profiles, optional `enable_internal_access` (Regional Internal ALB + Serverless NEG + Shielded IAP OIDC proxy bastion), named Native Firestore DB + 2 composite indexes, Secret Manager, Cloud Run `/health` & `/ready`, Vertex Reasoning Engine |

---

## Security & Privacy Verification Highlights

- **Fail-Closed Auth & CSRF:** `APP_ENV=production` rejects non-`google_oauth` modes or short session secrets at startup; state-changing `/api/*` and `/auth/*` routes enforce `Origin`/`Referer` matching against `PUBLIC_BASE_URL` (`403` on mismatch).
- **Strict Browser Hardening:** Responses enforce `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; manifest-src 'self'; worker-src 'self'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `textContent`-only DOM rendering (`0` XSS execution in browser E2E); `/sw.js` caches static assets only and never caches `/api/*` or `/auth/*`.
- **Multi-Tenant Isolation:** Contract, reading, void, and planned-trip queries scope strictly by `user_id`; cross-user access returns `404` across HTTP and repository contracts.
- **PII & Ephemeral Media Protection:** Ingress chat messages, structured JSON logs, and scrubbed exceptions strip VINs, emails, phone numbers, driver licenses, and card strings; OpenTelemetry enforces `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=NO_CONTENT`. Uploaded PDFs (`<= 5 MB`, `<= 25 pages`) and camera odometer photos (`<= 8 MB`, magic-byte verified) are parsed in memory and discarded immediately.
- **Artifact Hygiene:** All 5 User Guide screenshots (`docs/images/01-*.png`–`05-*.png`) and `samples/synthetic_lease_contract.pdf` were scrubbed of metadata prior to commit.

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

Deferred: a memory-recall `adk eval` case (static eval sets cannot seed a prior conversation) and the `v0.3.0` git tag (applied at promotion).

---

## `v0.3.0rc1` Resolved Items (`B1`–`B3` & Curriculum Upgrades)

| ID | Area | Disposition (`v0.3.0rc1`) |
| --- | --- | --- |
| **`B1`** | Pending Confirmation Scoping & Auto-Expiry | Resolved via `filter_active_pending_confirmations()` (`10` user turns / `24h` auto-expiry + `expires_at` UI guidance) and turn-scoped `/api/chat` + `/api/hitl/resume` fallback replies |
| **`B2`** | Anomaly Hint Formatting | Resolved via thousands-separated `{reading_miles:,} mi` formatting in `record_odometer_reading` confirmation hints |
| **`B3`** | Queued Turn UX | Resolved via non-blocking `inFlightTurns` queue rendering `Active:` / `Queued (#N):` indicators in `#chat-typing-list` |
| **`M-1`** | Proactive Sanitized Memory Recall | Resolved via `SafePreloadMemoryTool` (`1.5s` timeout, PII redaction, injection filtering, OTel child span, post-tool continuation skip) |
| **`M-2`** | Live Spec Alignment | Resolved by syncing `specs/milewise-spec.md` (`1.2.0`) and `tests/invariants/test_tool_docstrings.py` |
