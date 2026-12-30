# MileWise — Lease Mileage Concierge

**Version:** `v0.3.0rc3` · **Framework:** Google ADK `2.17.1` · **Storage:** SQLite (Local) / Cloud Firestore (GCP)

MileWise tracks vehicle lease mileage against prorated daily allowances, captures dashboard odometer photos ephemerally, flags anomalous odometer submissions before persistence, separates speculative trips from confirmed commitments, and computes deterministic Turn-In, Mileage Pre-Buy, and Lease Buyout comparisons.

![MileWise Overview Dashboard](docs/images/01-dashboard-overview.png)

---

## Architecture Highlights

```mermaid
flowchart LR
  UI["Responsive PWA Cockpit UI (CSP + Origin CSRF)"] --> API["FastAPI Dashboard (/api/*, /auth/*)"]
  API --> AUTH["Google OAuth 2.0 / OIDC + HMAC Cookie"]
  API --> ADK["ADK 2.17.1 Chat Root (milewise_concierge, max_llm_calls=12)"]
  ADK --> CE["contract_extractor (AgentTool mode=task Pro)"]
  ADK --> FS["financial_strategist (AgentTool mode=task Pro)"]
  ADK --> PL["3 Plugins: Policy / Observability / Memory"]
  API --> SVC["LedgerService (Deterministic Math + Anomalies)"]
  SVC --> REPO["LedgerRepository: SQLite (Local) / Firestore (GCP)"]
```

- **Strict Math Determinism:** All mileage pace (`>=14d` `30d`/`90d` windows or contract baseline), overage penalties, break-even trip distances, and 4 anomaly detectors (`backwards_reading`, `daily_spike`, `pace_outlier_3x`, `adjacent_digit_transposition`) execute deterministically inside `LedgerService`.
- **Bounded Orchestration + Read-Only `AgentTool`s:** `milewise_concierge` runs `EventsCompactionConfig(compaction_interval=5, overlap_size=1)` and `RunConfig(max_llm_calls=12)` (`90s` request timeout), while `contract_extractor` and `financial_strategist` stay isolated read-only `AgentTool`s (`mode="task"`, `disallow_transfer_to_parent/peers=True`, zero `transfer_to_agent` loops).
- **Month-over-Month & Split Copilot UI (`v0.3.0rc3`):** Option B split workspace with tabbed analytics (`Pace & MoM Chart`, `Ledger & Trips`, `Buyout & What-If`), hoverable month-over-month bars with 3-month rolling average, and a collapsible formatted-Markdown Concierge rail.
- **Ephemeral PDF & Camera Photo Extraction:** Uploaded lease PDFs (`<= 5 MB`, `<= 25 pages`) and dashboard odometer photos (`<= 8 MB` JPEG/PNG/WebP/HEIC via `POST /api/readings/extract-photo`) are processed strictly in memory and discarded immediately without saving raw media bytes.
- **Fail-Closed Auth & Web Hardening:** Real Google OAuth 2.0/OIDC login with optional email/domain allowlists, HMAC-signed `HttpOnly`/`SameSite=Lax` cookies, strict `Content-Security-Policy`, `Origin`/`Referer` CSRF validation, and `textContent`-only DOM updates.
- **Privacy-Preserving Observability:** Single-line structured JSON intent/outcome logs (SHA-256 hashed user IDs, regex PII scrubbing on chat ingress/logs/errors) plus OpenTelemetry tracing with `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=NO_CONTENT`.

---

## AgentOps Rubric Traceability

| Category | Implementation Evidence | Verification |
| --- | --- | --- |
| **Tool & Interface** | 11 typed ADK tools (`list_my_contracts`, `list_recent_readings`, domain read/write tools), Pydantic v2 cross-field schemas, pre-validated HITL `void` | `tests/unit/test_tools_and_contracts.py`, `tests/unit/test_v020_audit_regressions.py`, `tests/invariants/test_tool_docstrings.py` |
| **Context & Memory** | Per-turn `InstructionProvider`s, sliding compaction `(5, 1)`, SQLite/Vertex sessions, best-effort `after_run_callback` memory enqueue (driver turns only), bounded `SafePreloadMemoryTool` recall (`1.5s`, sanitized, no recalled figures) | `tests/integration/test_m0_adk_spike.py`, `tests/integration/test_agent_orchestration_and_plugins.py`, `tests/security/test_rc2_memory_and_policy_hardening.py` |
| **Orchestration & HITL** | Flash root + 2 Pro `AgentTool`s (`max_llm_calls=12`, `90s` timeout), deduped confirmation gates, real error propagation | `tests/integration/test_dashboard_api.py`, `tests/integration/test_v020_chat_hitl_and_photo.py`, `evals/hitl_trajectory.evalset.json` |
| **Observability & PII** | `MileWiseObservabilityPlugin` intent/outcome JSON logs + OTel spans (`NO_CONTENT`), ingress `PiiRedactor`, ephemeral PDF discard | `tests/security/test_pii_redactor.py`, `tests/security/test_agent_security_plugins.py` |
| **Infra & CI/CD** | Parameterized Terraform (`terraform/`) w/ `restricted_org` & `public` profiles, Secret Manager, GitHub Actions CI + Firestore emulator + live `adk eval` | `terraform validate`, `.github/workflows/ci.yml`, `evals/golden_dataset.evalset.json` |

---

## Quickstart & Documentation

- **Full Walkthrough & Screenshots:** See [GUIDE-20261230-milewise-user-guide-v1.0.0.md](docs/guides/GUIDE-20261230-milewise-user-guide-v1.0.0.md).

```bash
# 1. Install locked Python 3.13 environment
uv sync --dev

# 2. Run local dashboard (dev_local auth mode for local testing)
uv run uvicorn dashboard.main:app --host 127.0.0.1 --port 8080

# 3. Run unit, invariant, security, performance, integration, and browser E2E checks
uv run ruff check app dashboard evals tests
uv run ty check app dashboard evals
uv run pytest -v tests/
```

---

## Cloud Deployment (`terraform/`)

MileWise supports two Terraform profiles via `var.deploy_profile`, plus optional zero-public-IP IAP bastion ingress for restricted orgs:

1. **`restricted_org` *(Default)*:** Cloud Run `INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER` with no public `allUsers` invoker binding.
   - **With `enable_internal_access = false` *(Default)*:** Provisions Cloud Run, Firestore, Vertex Reasoning Engine, and Secret Manager cleanly; test real OAuth locally at `PUBLIC_BASE_URL=http://localhost:8080` against live GCP backends.
   - **With `enable_internal_access = true` *(Internal ALB + IAP Bastion)*:** Provisions a dedicated VPC (`10.20.0.0/24` + `10.20.1.0/24` proxy-only subnet), Regional `INTERNAL_MANAGED` Application Load Balancer + Serverless NEG, and a zero-external-IP Shielded VM (`milewise-bastion`) running a stdlib Python 3 OIDC-injecting reverse proxy on port `8080` (`roles/iap.tunnelResourceAccessor` for `var.iap_tunnel_members`). Open the UI at `http://localhost:8080` through `gcloud compute start-iap-tunnel`.
2. **`public` *(Personal GCP / Phone PWA Access)*:** Cloud Run `INGRESS_TRAFFIC_ALL` with mandatory app-layer Google OAuth + `ALLOWED_EMAILS` allowlist enforcement so you can install MileWise on your phone home screen and use mobile camera odometer capture directly over `https://*.run.app` (`deploy_profile = "public"`, `allowed_emails = "you@gmail.com"` in `terraform.tfvars`).

```bash
cp terraform/terraform.tfvars.example terraform/terraform.tfvars
terraform -chdir=terraform init
terraform -chdir=terraform apply

# When enable_internal_access = true, open a local IAP tunnel to the hosted Cloud Run UI:
$(terraform -chdir=terraform output -raw iap_tunnel_command)
```

After `terraform apply`, populate your OAuth client credentials out-of-band into Secret Manager:

```bash
printf "%s" "<CLIENT_ID>" | gcloud secrets versions add milewise-oauth-client-id --data-file=-
printf "%s" "<CLIENT_SECRET>" | gcloud secrets versions add milewise-oauth-client-secret --data-file=-
```

> All lease-end turn-in, mileage pre-buy, and buyout net-equity numbers are informational estimates; consult your lessor payoff quote and local tax authority before transacting.
