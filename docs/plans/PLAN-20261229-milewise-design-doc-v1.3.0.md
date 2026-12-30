# MileWise — System Design Document (`milewise`)

**Version:** `1.3.0` (`1.3-20261229-154042`) · **Status:** `DESIGN_FREEZE_REVIEW` · **Timezone:** `America/Los_Angeles` (PST)  
**Author:** `lutfirachman` · **Target:** `95 / 95 pts` AgentOps Code Review Matrix (due `Jan 29, 2027`) · **Repo:** `https://github.com/lutfirachman/milewise` *(published at M4 release)*  
**Stack:** Cloud Run (`FastAPI` + `google-adk==2.17.1`), `Cloud Firestore` (GCP) / `SQLite` (local), `Vertex AI Agent Engine` (Sessions + Memory Bank), `Secret Manager`, `Google OAuth 2.0 / OIDC`

---

## 1. Problem, Scope & Non-Goals

Lease drivers track mileage in static notes and discover excess-mile penalties too late to adjust trips or evaluate pre-buy bundles and buyouts.

- **Scope:** Deterministic lease math and ledger invariants (`LedgerService`) paired with an ADK 2.17.1 multi-agent backend for ephemeral PDF clause extraction, natural-language odometer logging, advisory habit memory, and 4-option lease-end modeling.
- **Explicit Non-Goals:** No autonomous outbound email/calendar writes, no live vehicle telematics, no third-party vehicle valuation scraping, no per-instance in-memory rate limiter (rely on Cloud Run `max_instance_count`, concurrency caps, `5 MB` upload cap, and `25`-page PDF cap), and no YouTube video *(complete screenshot-backed User Guide + in-app `📖 User Guide` tab instead)*.

---

## 2. Agent Topology, Model Routing & HITL Architecture

### 2.1 ADK 2.17.1 Topology (`google-adk==2.17.1`, `https://pypi.org/simple` lock)

ADK `Workflow` LLM nodes default to `single_turn` with `include_contents='none'` (dropping multi-turn history and breaking `EventsCompactionConfig`), while `AgentTool` executes inside an isolated `InMemorySessionService` that cannot resume `adk_request_confirmation`. MileWise avoids both failure modes:

- **Chat Root (`milewise_concierge`, `FLASH_MODEL` default `gemini-3.8-flash`, `include_contents='default'`):** Wrapped in `App(resumability_config=ResumabilityConfig(is_resumable=True), events_compaction_config=EventsCompactionConfig(compaction_interval=5, overlap_size=1), plugins=[MileWisePolicyPlugin(), MileWiseObservabilityPlugin(), MileWiseMemoryPlugin()])`. Owns all 9 tools, direct odometer logging/voiding, and all 4 confirmation gates via `FunctionTool(require_confirmation=...)`.
- **Read-Only Specialists (`PRO_MODEL` default `gemini-3.1-pro-preview`, zero HITL inside specialists):**
  - `contract_extractor`: Called by `POST /api/contracts/extract` inside a throwaway in-memory runner with `types.Part.from_bytes(pdf_bytes, "application/pdf")` (raw PDF bytes never enter session events and are discarded immediately); also attached as a read-only `single_turn` sub-agent (`_SingleTurnAgentTool` running in parent session via `ctx.run_node`) for clause Q&A.
  - `financial_strategist`: Attached as a read-only `single_turn` sub-agent using deterministic read tools to evaluate trip and lease-end options; root executes any follow-on write.
- **No Stock ADK Server:** Production exposes only MileWise's FastAPI routes; ADK's `/apps/{app}/users/{user_id}/...` server is never mounted.

```mermaid
flowchart TD
    UI["Browser UI + Health Probes (/health, /ready, User Guide Tab)"] --> Auth["Google OAuth 2.0/OIDC Cookie + Origin Check"]
    UI -->|"POST /api/contracts/extract (<=5 MB PDF)"| PdfRunner["Throwaway In-Memory Runner: contract_extractor (PRO_MODEL)"]
    PdfRunner -->|"Discard PDF bytes; return JSON"| UI

    Auth --> App["ADK 2.17.1 App (Resumability + Compaction 5/1 + 3 Plugins)"]
    App --> Root["Chat Root: milewise_concierge (FLASH_MODEL)"]
    Root -->|"Read-only single_turn sub_agents"| Specs["contract_extractor / financial_strategist (PRO_MODEL)"]
    Root -->|"9 Tools (4 gated via FunctionTool require_confirmation)"| Svc["Shared LedgerService (Invariants + Transaction + user_id)"]

    Svc --> Repo["LedgerRepository (SQLite Local / Firestore Named DB)"]
    App --> State["Sessions & Memory (DatabaseSessionService / VertexAiSession + MemoryBank)"]
```

### 2.2 Confirmation Gates (`4` High-Impact Writes) & Resume Contract

- **Confirmation Scope:** `save_lease_contract` (`True`), `void_or_correct_odometer_reading` (`True`), `add_planned_trip` (`True` — keeps habit memory advisory until user-confirmed), and `record_odometer_reading` (`is_anomalous_reading` callable: backwards read, `>300 mi/day` spike, `>3x` trailing pace when `>=3` readings exist, or adjacent digit transposition such as `14,820 -> 18,420`). *Accepted risk:* non-anomalous chat readings write immediately and are reversible via `void_or_correct_odometer_reading`.
- **Unconfirmed Draft Generation:** `draft_lessor_or_calendar_action` only returns text/`requires_manual_send=True` -> no confirmation gate.
- **Tamper-Resistant Resume:** Approval cards display raw `function_call.args` from the stored session event, never model prose. `/api/hitl/resume` enforces idempotency via `function_call_id` and re-validates invariants transactionally (`409 Conflict` if ledger state drifted).

### 2.3 Plugins & Server-Side Memory Loop

- **Policy (`MileWisePolicyPlugin`):** `before_model_callback` screens prompt injections; `after_model_callback` verifies a deterministic calculator tool ran in the current turn (per-turn since `v0.3.0rc2`; a HITL resume counts as the same turn) before projection/cost claims — on miss, issues one retry prompting tool usage, then returns a fixed safe fallback. Dashboard KPIs render strictly from structured API JSON, never prose.
- **Ingress & Telemetry PII (`MileWiseObservabilityPlugin` + `MileWiseMemoryPlugin`):** `on_user_message_callback` scrubs chat PII (VIN, SSN, DL, account #, email, phone, street address) *before* session persistence. `PiiRedactor` scrubs structured JSON logs, OTel spans (`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=NO_CONTENT`, `ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false`), HITL payloads, and error envelopes. *Trust boundary:* uploaded PDFs reach Gemini unredacted for extraction; redaction governs telemetry, session storage, and memory.
- **Async Memory Enqueue:** `MileWiseMemoryPlugin.after_run_callback` sends only the current turn's scrubbed events via `add_events_to_memory`. Because `VertexAiMemoryBankService` sends `wait_for_completion=False`, awaiting enqueues cleanly (`<300ms`) without Cloud Run idle CPU flags, using Memory Bank's managed extraction model. Since `v0.3.0rc2` only driver-authored turns are enqueued, and override attempts are never stored.
- **Bounded Memory Preload (`v0.3.0rc1`+):** `SafePreloadMemoryTool` searches memory on fresh user turns only (`1.5s` timeout, max `8` entries / `2,000` chars) and injects a request-scoped `<PAST_CONVERSATIONS>` block. Recalled text is treated as untrusted data: delimiters are stripped, PII is scrubbed, and lines matching override patterns or quoting mileage/cost figures are dropped. The policy plugin identifies the injected block by object identity, never by its text.

---

## 3. Tool Suite (`9` Tools) & Deterministic Formulas

### 3.1 Tool Contracts (Strict Pydantic v2 Schemas & Google Docstrings)

| Tool Function | Inputs / Confirmation | Output / Recovery Behavior |
| --- | --- | --- |
| `extract_lease_contract_terms` | `raw_text`, `filename` (read-only) | `ExtractedLeaseTerms` (term, cap, `$/mi`, residual, disp/buyout fees, `missing_fields`) · lists missing fields so model asks rather than guesses |
| `save_lease_contract` | `LeaseContractInput` (`require_confirmation=True`) | `SavedContractResult` (`contract_id`, `annual_allowance`, `daily_budget_miles`) · rejects invalid dates or negative rates |
| `record_odometer_reading` | `OdometerEntryInput` (`is_anomalous_reading`) | `RecordedReadingResult` (`reading_id`, `delta_miles`, `days_since_last`, `miles_per_day`, `anomaly_flags`) · pauses on anomaly |
| `void_or_correct_odometer_reading` | `contract_id`, `target_reading_id`, `reason`, optional correction (`True`) | `VoidCorrectionResult` (`voided_reading_id`, `replacement_reading_id`, `audit_event_id`) · immutable `audit_log` entry |
| `add_planned_trip` | `contract_id`, `title`, `trip_miles`, `planned_date` (`True`) | `PlannedTripResult` (`trip_id`, `updated_projected_end_miles`) · prevents silent memory-driven math drift |
| `calculate_mileage_projection` | `contract_id`, optional `as_of_date` (read-only) | `MileageProjection` (`status`, `baseline_projected_miles`, `future_planned_miles`, `estimated_overage_cost_usd`, `is_stale_reading`) |
| `simulate_trip_overage_impact` | `contract_id`, `trip_miles`, `rental_estimate_usd`, `second_car_mpg_delta_usd` | `TripImpactComparison` (`incremental_lease_cost_usd`, `rental_net_delta_usd`, `recommended_vehicle`, `breakeven_miles`) |
| `compare_end_of_lease_options` | `contract_id`, `estimated_market_value_usd`, `early_mile_bundle_rate_usd`, `sales_tax_rate_pct`, `third_party_buyout_allowed` | `LeaseOptionsMatrix` (`turn_in_cost`, `prebuy_cost`, `buyout_total_cost`, `buyout_net_equity`, `recommendation`, `estimate_disclaimer`) |
| `draft_lessor_or_calendar_action` | `action_type`, `contract_id`, `summary` (read-only) | `DraftActionArtifact` (`action_type`, `artifact_text`, `requires_manual_send=True`) |

### 3.2 Projection & Lease-End Math (`LedgerService`, User Timezone Default `America/Los_Angeles`)

Calendar `today` converts UTC using the authenticated user's IANA timezone. Core formulas:
- `miles_driven = latest_active_reading - start_odometer`; `elapsed_days = max(1, (as_of_date - start_date).days)`; `remaining_days = max(0, (end_date - as_of_date).days)`.
- `trailing_daily_pace = (latest_miles - baseline_miles) / max(1, (latest_date - baseline_date).days)` over the trailing `30d` (or `90d` if `<2` points in `30d`, fallback `start_odometer` at `start_date`).
- `future_planned_miles = sum(trip_miles for planned trips where as_of_date < planned_date <= end_date)`; `baseline_projected = miles_driven + trailing_daily_pace * remaining_days`; `projected_end_miles = baseline_projected + future_planned_miles` *(displayed separately in UI)*.
- `projected_overage_miles = max(0, projected_end_miles - total_miles_allowed)`; `overage_cost = projected_overage_miles * excess_mile_rate_usd`; status: `over_cap` (`> cap`), `caution` (`>= 90%` cap), else `on_track`; `is_stale_reading = (as_of_date - latest_reading_date).days > 30`.
- Lease-end estimates (all explicitly labeled informational): `turn_in_cost = overage_cost + disposition_fee_usd`; `prebuy_cost = projected_overage_miles * early_mile_bundle_rate_usd + disposition_fee_usd` *(warns bundles are non-refundable)*; `buyout_total_cost = residual_value_usd * (1 + sales_tax_rate_pct / 100) + purchase_option_fee_usd`; `buyout_net_equity = estimated_market_value_usd - buyout_total_cost` *(flags `third_party_buyout_allowed=false`)*.

**Worked Example:** `36 mo (1,095d)`, `36,000 mi`, `$0.25/mi`, `start_odometer=50`, `disp=$395`, `residual=$24,000`, `buyout_fee=$300`, `tax=8.5%`, `market=$27,500`. At Day `365`, reading `14,050` (`14,000` driven, `38.36 mi/day`) + `1,000 mi` confirmed planned trips -> `baseline=42,000 mi`, `projected_end=43,000 mi` (`7,000` over). Turn-in `$2,145` (`$1,750 + $395`), Pre-buy (`$0.18/mi`) `$1,655`, Buyout `$26,340` (`+$1,160` net equity).

---

## 4. API, Storage, Auth & Failure Contracts

### 4.1 HTTP Endpoints (FastAPI Single Container)

| Method & Path | Auth | Request / Response Contract |
| --- | --- | --- |
| `GET /health` · `GET /ready` | None | `200 {"status":"ok","version":APP_VERSION}` · `200 {"status":"ready","backend":LEDGER_BACKEND}` *(avoids Cloud Run reserved `*z` paths)* |
| `GET /auth/login` · `/auth/callback` · `POST /auth/logout` · `GET /api/me` | OAuth / Cookie | Google OAuth 2.0/OIDC Code flow w/ CSRF `state` -> HMAC `HttpOnly`, `SameSite=Lax`, `Secure` (HTTPS only) cookie (`MILEWISE_SESSION_SECRET`) |
| `GET /api/dashboard?contract_id=...` | Cookie | `{"contract", "projection", "readings", "planned_trips", "pending_confirmations", "app_version"}` |
| `POST /api/contracts/extract` | Cookie | `multipart/form-data` (`<= 5 MB` -> `413`, `%PDF-` + `<= 25 pp` -> `400`) -> `ExtractedLeaseTerms` |
| `POST /api/contracts` · `POST /api/readings` · `POST /api/readings/{id}/void` · `POST /api/trips` | Cookie + Origin | Typed Pydantic inputs returning `201`/`200` updated resource; cross-user ID returns `404` |
| `POST /api/chat` | Cookie + Origin | `{"session_id", "contract_id", "message"}` -> `{"session_id", "reply", "pending_confirmations", "tool_results"}` |
| `POST /api/hitl/resume` | Cookie + Origin | `{"session_id", "function_call_id", "confirmed", "modified_args"}` -> idempotent result (`409` on stale state) |

### 4.2 Dual Storage, Indexes & Config (`app/config.py`)

- **Config (`BaseSettings`):** `APP_ENV`, `AUTH_MODE` (`google_oauth|dev_local`; validator rejects `dev_local` when `APP_ENV=production`), `PUBLIC_BASE_URL`, `ALLOWED_EMAIL_DOMAINS`, `ALLOWED_EMAILS`, `GOOGLE_CLOUD_LOCATION` (`global`), `GOOGLE_CLOUD_AGENT_ENGINE_LOCATION` (`us-central1`), `FIRESTORE_DATABASE` (`milewise`), `FLASH_MODEL`, `PRO_MODEL`, `LEDGER_BACKEND` (`sqlite|firestore`), `SESSION_BACKEND`, `MEMORY_BACKEND`.
- **Schema (`LedgerRepository`):** Firestore uses named database `milewise` (avoiding `(default)` collisions) with documents under `users/{user_id}/contracts/{contract_id}`, `.../readings/{reading_id}`, `.../planned_trips/{trip_id}`, and `.../audit_log/{event_id}` (mirrored in SQLite with `UNIQUE(user_id, idempotency_key)`). Anomaly detection + odometer insert execute inside a single transaction.
- **Firestore Composite Indexes (`terraform/firestore.tf`):** `readings(status ASC, reading_date DESC)` and `planned_trips(status ASC, planned_date ASC)`.
- **Browser Security:** DOM updates use `textContent` only; headers enforce `CSP: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`; state-changing routes validate `Origin`/`Referer` against `PUBLIC_BASE_URL`.

### 4.3 Failure-Mode Matrix

| Failure Case | Runtime Behavior |
| --- | --- |
| **Memory Bank enqueue fails / times out** | Log scrubbed warning and return chat response normally (never fail user turn) |
| **Ledger write succeeds, session append fails** | Tool return + `audit_log` committed; `/api/dashboard` reads fresh ledger truth; log orphaned `trace_id` |
| **HITL resume after Cloud Run cold start** | `VertexAiSessionService` / `DatabaseSessionService` reloads `requested_tool_confirmations` + `function_call_id` idempotently |
| **Contract extractor returns partial/malformed JSON** | Pydantic validation returns exact `missing_fields` + explicit HTTP `422` / UI editable review form |
| **Ledger changes between pause and resume (`409`)** | Transactional `LedgerService` guard aborts resume with `409 Conflict` and prompts user to refresh |

---

## 5. UI, Terraform Profiles, Testing & CI/CD

- **UI Scope (`Lean` + Accessible):** Adaptive `1280px`–`3840px` + `390px` layout (`clamp()`, zero horizontal overflow, WCAG AA contrast/keyboard focus), KPI strip, SVG burn-down chart, stale-reading banner (`>30d`), **lean Odometer Ledger** (sort, filter pills, expandable notes, void dialog), HITL cards, `<span id="env-version-badge">` + `?v=` cache-busters, and `📖 User Guide` tab. Playwright captures 5 screenshots (`docs/images/01-…`–`05-…`) using synthetic user `alex.driver@example.com` (`dev_local`, PNG/PDF metadata stripped) for `docs/guides/GUIDE-<YYYYMMDD>-milewise-user-guide-v1.0.0.md`.
- **Terraform (`terraform/`):** Supports `var.deploy_profile = "public"` (`INGRESS_TRAFFIC_ALL`, public invoker, app OAuth gates browsers) and `"restricted_org"` (`INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER`, IAM-only invoker). When `var.enable_internal_access = true`, `internal_access.tf` also provisions a VPC (`10.20.0.0/24` + `10.20.1.0/24` proxy-only), a Regional `INTERNAL_MANAGED` ALB + Serverless NEG, and a zero-external-IP Shielded VM (`milewise-bastion`) running a stdlib Python 3 OIDC-injecting proxy on `:8080` gated by `roles/iap.tunnelResourceAccessor`, enabling live browser login over `gcloud compute start-iap-tunnel` without relaxing org policies. Creates `secrets.tf` (`random_password` for `MILEWISE_SESSION_SECRET`; documented OAuth secret population), `firestore.tf` (named DB + indexes), `agent_engine.tf`, `cloud_run.tf` (bootstrap placeholder image w/ `ignore_changes`, `/health` & `/ready` probes, `max_instance_count`).
- **4 Standalone Invariants & CI:** `tests/invariants/` holds `test_anti_hardcoding.py`, `test_tool_docstrings.py`, `test_version_sync.py`, and `test_public_hygiene.py` (generic leak patterns only — no private identifiers inside the public test). `.github/workflows/ci.yml` runs `ruff`, `ty`, `pytest tests/unit/ tests/invariants/ tests/integration/` (SQLite), `terraform fmt -check -recursive && validate`, plus a separate Firestore emulator contract job. `.github/workflows/live_eval.yml` triggers manual `adk eval` (`ROUGE-1`, LLM Judge, `IN_ORDER`). Public GitHub ships at **M4** as one clean squashed root commit after explicit approval.

---

## 6. Milestones (`M0`–`M4`) & Verification Gates

| Milestone | Scope | Gate Proof |
| --- | --- | --- |
| **M0** | `specs/milewise-spec.md`, pin `google-adk==2.17.1` in `uv.lock`, live `VertexAiSessionService` + SQLite verification spike (Turn 6 compaction + HITL resume + pending confirmation across compaction), `dashboard/mockups/milewise-v1.html` | • Spike integration test passes on both SQLite & Vertex Agent Engine<br>• User approves visual mockup |
| **M1** | `version.py`, `config.py`, schemas, `LedgerRepository` (SQLite + Firestore + transactional anomaly checks), `LedgerService`, 9 tools, `PiiRedactor`, `resolve_context()`, synthetic PDF, `unit/` & 4 `invariants/` | • `<5s` Tier 1 `pytest tests/unit/ tests/invariants/` + negative controls pass |
| **M2** | Chat root + 2 read-only Pro `single_turn` sub-agents, 4 HITL gates, Policy/Observability/Memory plugins, `on_user_message_callback` redaction, `integration/` + Firestore emulator suite | • `<20s` Tier 2 `pytest` (compaction, HITL resume, policy retry/fallback, repo contract) passes |
| **M3** | Auth/Origin/CSP FastAPI app, lean responsive UI, SVG chart, stale banner, void modal, HITL cards, `📖 User Guide` tab, Playwright 5-viewport `e2e/` + 5 stripped screenshots + User Guide + live `adk eval` | • Playwright passes at `1280×800`, `1920×1080`, `2560×1440`, `3840×2160`, `390×844`<br>• `adk eval` meets rubric thresholds |
| **M4** | `terraform/`, GitHub Actions CI, `README.md`, release report, live Cloud Run revision readiness + local-OAuth-on-live-GCP E2E verification, metadata/hygiene audit, public squashed release | • `terraform validate` + full `pytest` + live verification pass<br>• User approves M4 release & portal submit |

---

## Appendix A — 95-Point AgentOps Matrix & Curriculum Traceability

| Category (Pts) | Rubric Criterion | Code Evidence & Applied Curriculum Source |
| --- | --- | --- |
| **Tool & Interface (20)** | • Comprehensive Tool Docstrings<br>• Descriptive Naming<br>• Explicit JSON Schemas<br>• Guided Error Handling | • `app/tools/*.py` + `app/models/schemas.py` (`test_tool_docstrings.py`, recovery errors)<br>• *Agent Tools & Interoperability with MCP* (pp. 9–20; `day-2a`, `day-2b`) |
| **Context & Memory (20)** | • Robust System Instructions<br>• History Compaction<br>• Persistent Session State<br>• Async Memory Operations | • `app/prompts/constitution.py`, `EventsCompactionConfig(5, 1)` on chat root, `VertexAiSessionService` / SQLite + Firestore, `MileWiseMemoryPlugin.after_run_callback` (`add_events_to_memory`)<br>• *Context Engineering: Sessions, Memory* (pp. 6–70; `day-3a`, `day-3b`), *Agent Skills* (pp. 7–28) |
| **Orchestration (20)** | • Multi-Agent Patterns<br>• Strategic Model Routing<br>• Guardrails & Policy Plugins<br>• Human-in-the-Loop Hooks | • `milewise_concierge` (`FLASH_MODEL`) + `contract_extractor` & `financial_strategist` (`PRO_MODEL`), `MileWisePolicyPlugin`, 4 `FunctionTool(require_confirmation=...)` gates<br>• *Introduction to Agents* (pp. 19–26; `day-1b`), *Agent Quality* (pp. 22–30) |
| **Observability (20)** | • Structured JSON Logging<br>• Intent vs. Outcome Capture<br>• Distributed Tracing<br>• PII Redaction | • `MileWiseObservabilityPlugin` (JSON intent/outcome logs + OTel spans w/ `NO_CONTENT`), `PiiRedactor` + `on_user_message_callback` + immediate PDF discard<br>• *Agent Quality* (pp. 31–49; `day-4a`), *Vibe Coding Agent Security & Evaluation* (pp. 6–25) |
| **Infra & CI/CD (15)** | • Automated Evaluation Suites<br>• Infrastructure as Code<br>• Secure Secret Management | • Hermetic `ci.yml` + Firestore emulator job + manual `live_eval.yml` (`adk eval`), `terraform/`, Secret Manager + `resolve_context()`<br>• *Prototype to Production* (pp. 11–26), *Spec-Driven Production Grade Dev* (pp. 5–39; `day-4b`) |

---

## Revision History & Next Gate

| Version | Timestamp (PST) | Author | Summary |
| --- | --- | --- | --- |
| `1.3.1` | 2026-12-29 9:25 PM PST | `lutfirachman` | Added optional `enable_internal_access` Terraform module (`internal_access.tf`: VPC, Regional `INTERNAL_MANAGED` ALB + Serverless NEG, zero-external-IP Shielded IAP bastion OIDC proxy) and replaced reserved Firestore probe ID `__ready_probe__` with `ready-probe` on `/ready` |
| `1.3.0` | 2026-12-29 3:40 PM PST | `lutfirachman` | Fixed `/health`/`/ready` Cloud Run path collision, dropped Bearer IAM signature verification, moved HITL exclusively to chat root (2 read-only Pro sub-agents, 4 confirmation gates, idempotent resume), defined `/api/contracts/extract` ephemeral PDF runner, added dual-region env config, named Firestore DB/indexes/transactions, HTTP/API/math/failure contracts, browser CSP/Origin guards, Cloud Run deploy profiles, restored rubric page citations, and condensed to L6/L7 SDD format |
| `1.2.0` | 2026-12-29 3:10 PM PST | `lutfirachman` | Added Firestore dual repository, real Google OAuth, 9 tools, and release-only M4 publish |
| `1.1.0` | 2026-12-29 2:51 PM PST | `lutfirachman` | Added curriculum traceability matrix, UI standards, and screenshot User Guide plan |
| `1.0.0` | 2026-12-29 2:35 PM PST | `lutfirachman` | Initial SDD baseline |

> **Next Gate:** Confirm **SDD `v1.3.0`** to begin **M0** (`specs/milewise-spec.md`, internal `IMPL-TRACKER`, `google-adk==2.17.1` Vertex+SQLite spike, and `dashboard/mockups/milewise-v1.html`).
