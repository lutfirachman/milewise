# MileWise v0.2.1 Release Readiness Report

**Release Date:** `2026-12-30` · **App Version:** `v0.2.1` · **Framework:** Google ADK `2.17.1`

---

## Executive Summary

MileWise (`v0.2.1`) passes all automated functional, security, invariant, performance, browser E2E, live ADK evaluation, live multi-turn robustness audit (including same-session concurrency, clean HITL hints, precise PII scrubbing, and `<9s` Flash budget routing), multimodal PDF/photo vision, and Terraform validation gates for release readiness.

---

## Verification Matrix

| Check Suite | Command | Outcome | Notes |
| --- | --- | --- | --- |
| **Unit, Security, Perf, Invariants, Integration & E2E** | `uv run pytest -v tests/` | `60 passed, 2 skipped` | • Covers `R1`–`R4` and all `P0`/`P1`/`P2` audit regressions, `11`-tool HITL guards, PWA `/sw.js` & `/manifest.json`, ephemeral camera photo scan, HTML/prompt anti-hardcoding invariants, and `5×2` Light/Dark E2E<br>• Skipped locally: `firestore` emulator (runs in `.github/workflows/ci.yml`) and live Vertex M0 spike (verified `2/2` separately) |
| **Static Analysis & Typing** | `uv run ruff check app dashboard evals tests && uv run ty check app dashboard evals` | Passed (`0` diagnostics) | Enforces `E/F/W/I/B/UP/RUF` rules and full static type safety |
| **Live ADK HITL Trajectory Eval** | `uv run adk eval evals/milewise_eval_agent evals/hitl_trajectory.evalset.json --config_file_path evals/hitl_eval_config.json` | `1/1 passed` | `tool_trajectory_avg_score = 1.0` on anomalous odometer HITL pause |
| **Live ADK Golden Suite Eval** | `uv run adk eval evals/milewise_eval_agent evals/golden_dataset.evalset.json --config_file_path evals/eval_config.json` | `5/5 passed` | `tool_trajectory_avg_score = 1.0`, `final_response_match_v2 = 1.0`, and `response_match_score >= 0.30` across projection, lease-end compare, trip simulation, email draft, and prompt injection block |
| **Live Functional Robustness Audit** | Four live FastAPI + Gemini multi-turn harnesses (`Iterations 1–4`) | **`97/97` passed (Signed Off)** | • `39/39` (`audit_harness.py`) + `15/15` (`audit_harness2.py`) + `29/29` (`audit_harness3.py`) + `14/14` (`audit_harness4.py`)<br>• Verifies 3-parallel same-session turns (`[200, 200, 200]`), approve-vs-chat race (`200/200`), clean human hints across all 4 gated tools, preserved prose (`"in your account"`) vs. real account redaction, and `7.6–10.8s` direct budget routing via `calculate_mileage_projection` |
| **Live Multimodal Vision Smoke Tests** | `extract_contract_ephemeral` & `extract_odometer_photo_ephemeral` (`gemini-3.1-pro-preview`) | `8/8` PDFs + live photo scan exact | Scanned GIF form, blank & filled SEC templates, odd terms (`27`/`39`/`48` mo), zero-text raster, anti-hallucination/injection PDFs, plus live JPEG dashboard odometer extraction |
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

## Optional `v0.3` (`P3`) Backlog (Non-Blocking)

| ID | Area | Observation | Proposed Enhancement |
| --- | --- | --- | --- |
| **`B1`** | Pending Confirmation Scoping | Pending confirmations never expire, so fallback replies re-list older unresolved pendings joined with `" \| "` | • List only pendings created in the current turn inside fallback replies while keeping active approval cards visible<br>• Auto-expire stale pending confirmations after `N` turns or `24h` |
| **`B2`** | Anomaly Hint Formatting | Anomalous odometer hint prints unformatted numbers (e.g., `"95510 mi"`) | Format mileage numbers with thousands separators (`95,510 mi`) consistently across all 4 gated tool hints |
| **`B3`** | Queued Turn UX | Serialized concurrent same-session turns can wait up to `~21s` behind an active turn | Add a per-queued-turn typing/queued indicator in the chat UI |
