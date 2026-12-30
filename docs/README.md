# MileWise Documentation Index

Structured index of architecture plans, user guides, visual captures, and verification reports for **MileWise** (`milewise`).

## Architecture Plans (`docs/plans/`)

| Document | Version | Status | Summary |
| --- | --- | --- | --- |
| [PLAN-20261230-milewise-v0.3.0rc2-v1.0.0.md](plans/PLAN-20261230-milewise-v0.3.0rc2-v1.0.0.md) | `1.0.0` | `IN_VERIFICATION` | `v0.3.0rc2` pre-promotion review fixes: injection-screen bypass, stricter memory sanitizing, per-turn tool-grounded math, first-message session race, and documentation gaps |
| [PLAN-20261230-milewise-v0.3.0rc1-v1.0.0.md](plans/PLAN-20261230-milewise-v0.3.0rc1-v1.0.0.md) | `1.0.0` | `COMPLETE` | `v0.3.0rc1` backlog (`B1`–`B3`) + curriculum upgrades (`M-1` `SafePreloadMemoryTool`, `M-2` `specs/milewise-spec.md` `1.2.0`): turn-scoped HITL replies + `10`-turn/`24h` auto-expiry, comma-formatted anomaly hints, per-queued-turn typing UI, and proactive sanitized memory recall |
| [PLAN-20261230-milewise-v0.2.1-v1.0.0.md](plans/PLAN-20261230-milewise-v0.2.1-v1.0.0.md) | `1.0.0` | `COMPLETE` | `v0.2.1` patch plan (`R1`–`R4`): per-session `asyncio.Lock` + `StaleSessionError` reload-retry/`409`, clean HITL hint formatting, `_ACCT_RE` `>=4`-digit precision, and direct Flash monthly/daily remaining budget projection (`<9s`) |
| [PLAN-20261230-milewise-v0.2.0-v1.0.0.md](plans/PLAN-20261230-milewise-v0.2.0-v1.0.0.md) | `1.0.0` | `COMPLETE` | `v0.2.0` hardening & mobile PWA plan: `AgentTool` topology (`max_llm_calls=12`, `90s` timeout), 11 tools, `>=14d` pace floor, pre-validated HITL `void` + error surfacing, PWA + ephemeral camera odometer scan |
| [PLAN-20261229-milewise-design-doc-v1.3.0.md](plans/PLAN-20261229-milewise-design-doc-v1.3.0.md) | `1.3.0` | `BASELINE` | External-safe MileWise SDD: `google-adk==2.17.1` chat concierge, 4 confirmation gates, ephemeral `/api/contracts/extract`, Firestore named DB + SQLite, Google OAuth/OIDC + CSP/Origin, `/health` & `/ready`, dual deploy profiles & `M0`–`M4` gates |

## Release Notes (`CHANGELOG.md`)

- [CHANGELOG.md](../CHANGELOG.md) — `v0.3.0rc2`, `v0.3.0rc1`, `v0.2.1`, `v0.2.0`, and `v0.1.0` milestone summary.

## Guides (`docs/guides/`)

| Document | Version | Status | Summary |
| --- | --- | --- | --- |
| [GUIDE-20261230-milewise-user-guide-v1.0.0.md](guides/GUIDE-20261230-milewise-user-guide-v1.0.0.md) | `1.2.0` | `COMPLETE` | End-to-end MileWise user walkthrough (incl. approval expiry, queued turns, cross-session memory, PWA install & camera odometer scan) with 5 metadata-scrubbed workflow captures (`docs/images/01-*.png`–`05-*.png`) |

## Reports (`docs/reports/`)

| Document | Version | Status | Summary |
| --- | --- | --- | --- |
| [REPORT-20261230-milewise-release-v1.0.0.md](reports/REPORT-20261230-milewise-release-v1.0.0.md) | `v0.3.0rc2` | `IN_VERIFICATION` | Release readiness matrix covering pytest (`69 passed, 2 skipped`), ruff/ty, live ADK evals (`6/6`), `5×2` Light/Dark Playwright E2E, Terraform validation, and security controls; independent robustness audit of `v0.3.0rc2` pending (`v0.3.0rc1` baseline `97/97`) |
