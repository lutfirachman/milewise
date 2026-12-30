# MileWise v0.1.0 Release Readiness Report

**Release Date:** `2026-12-30` · **App Version:** `v0.1.0` · **Framework:** Google ADK `2.17.1`

---

## Executive Summary

MileWise (`v0.1.0`) passes all automated functional, security, invariant, performance, browser E2E, live ADK evaluation, and Terraform validation gates for release readiness.

---

## Verification Matrix

| Check Suite | Command | Outcome | Notes |
| --- | --- | --- | --- |
| **Unit, Security, Perf, Invariants, Integration & E2E** | `uv run pytest -v tests/` | `45 passed, 2 skipped` (`14.00s`) | Skipped locally: `firestore` emulator (requires `FIRESTORE_EMULATOR_HOST`, wired in `.github/workflows/ci.yml`) and live Vertex M0 spike (verified `2/2` separately with `RUN_LIVE_VERTEX_SPIKE=1`) |
| **Static Analysis & Typing** | `uv run ruff check app dashboard evals tests && uv run ty check app dashboard evals` | Passed (`0` diagnostics) | Enforces `E/F/W/I/B/UP/RUF` rules and full static type safety |
| **Live ADK HITL Trajectory Eval** | `uv run adk eval evals/milewise_eval_agent evals/hitl_trajectory.evalset.json` | `1/1 passed` | `tool_trajectory_avg_score = 1.0` on anomalous odometer HITL pause |
| **Live ADK Golden Suite Eval** | `uv run adk eval evals/milewise_eval_agent evals/golden_dataset.evalset.json` | `5/5 passed` | `tool_trajectory_avg_score = 1.0`, `final_response_match_v2 = 1.0`, and `response_match_score >= 0.25` across projection, lease-end compare, trip simulation, email draft, and prompt injection block |
| **Playwright Multi-Viewport E2E** | `tests/e2e/test_dashboard_playwright.py` | Passed (`5/5` viewports) | `1280x800`, `1920x1080`, `2560x1440`, `3840x2160`, `390x844`; `0` console/page/CSP errors, `0` horizontal overflow |
| **Terraform Infrastructure** | `terraform -chdir=terraform fmt -check -recursive && validate` | `Success! The configuration is valid.` | `restricted_org` & `public` profiles, optional `enable_internal_access` (Regional Internal ALB + Serverless NEG + Shielded IAP OIDC proxy bastion), named Native Firestore DB + 2 composite indexes, Secret Manager, Cloud Run `/health` & `/ready`, Vertex Reasoning Engine |

---

## Security & Privacy Verification Highlights

- **Fail-Closed Auth & CSRF:** `APP_ENV=production` rejects non-`google_oauth` modes or short session secrets at startup; state-changing `/api/*` and `/auth/*` routes enforce `Origin`/`Referer` matching against `PUBLIC_BASE_URL` (`403` on mismatch).
- **Strict Browser Hardening:** Responses enforce `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `textContent`-only DOM rendering (`0` XSS execution in browser E2E).
- **Multi-Tenant Isolation:** Contract, reading, void, and planned-trip queries scope strictly by `user_id`; cross-user access returns `404` across HTTP and repository contracts.
- **PII & Ephemeral PDF Protection:** Ingress chat messages, structured JSON logs, and scrubbed exceptions strip VINs, emails, phone numbers, driver licenses, and card strings; OpenTelemetry enforces `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=NO_CONTENT`. Uploaded PDFs (`<= 5 MB`, `<= 25 pages`) are parsed in memory and discarded immediately.
- **Artifact Hygiene:** All 5 User Guide screenshots (`docs/images/01-*.png`–`05-*.png`) and `samples/synthetic_lease_contract.pdf` were scrubbed of metadata prior to commit.
