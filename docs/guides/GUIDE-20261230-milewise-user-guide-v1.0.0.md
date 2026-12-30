# MileWise User Guide

**Version:** `1.3.0` (`v0.3.0rc3` app) · **Last Updated:** `2026-12-30`

MileWise is an ADK-powered Lease Mileage Concierge that pairs deterministic lease math (`LedgerService`) with cautious Gemini agents, Human-in-the-Loop (HITL) approvals, and privacy-first ephemeral PDF parsing.

---

## 1. Quickstart (Local Development)

### Prerequisites

- Python `3.11–3.13` and `uv`
- *(Optional for live Gemini chat & `adk eval`)* Google Cloud project with Vertex AI enabled and ADC credentials configured

### Install & Launch Locally

```bash
uv sync --dev
uvicorn dashboard.main:app --host 127.0.0.1 --port 8080
```

Open `http://127.0.0.1:8080` and click **Sign In with MileWise** (in `dev_local` mode, this opens a signed session cookie for `alex.driver@example.com`).

---

## 2. Configuring Google OAuth 2.0 (Production & Cloud Run)

When running with `APP_ENV=production`:

1. Create an **OAuth 2.0 Web Client** in Google Cloud Console (`APIs & Services -> Credentials`).
2. Register your authorized redirect URI:
   - **Direct / Public HTTPS:** `https://<YOUR_PUBLIC_BASE_URL>/auth/callback`
   - **Restricted Org (`enable_internal_access = true` via IAP Bastion):** `http://localhost:8080/auth/callback` *(matching `PUBLIC_BASE_URL=http://localhost:8080`)*
3. Configure environment variables or Secret Manager bindings:
   - `AUTH_MODE=google_oauth` *(enforced; fail-closed in production)*
   - `PUBLIC_BASE_URL` *(exact browser origin, e.g. `https://<YOUR_HOST>` or `http://localhost:8080` over IAP tunnel)*
   - `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_SECRET`
   - `MILEWISE_SESSION_SECRET` *(minimum 16 random characters for HMAC cookie signing)*
   - `ALLOWED_EMAIL_DOMAINS` and/or `ALLOWED_EMAILS` *(optional comma-separated access allowlist)*
4. If accessing Cloud Run inside a `restricted_org` VPC (`enable_internal_access = true`), open your workstation IAP tunnel and browse to `http://localhost:8080`:

```bash
gcloud compute start-iap-tunnel milewise-bastion 8080 \
  --local-host-port=localhost:8080 \
  --zone=us-central1-a \
  --project=your-gcp-project-id
```

- **Local port conflict?** If `8080` is already bound on your workstation, set `iap_local_port` and `public_base_url` (for example `8180` and `http://localhost:8180`) in Terraform and register `http://localhost:<PORT>/auth/callback` in Cloud Console.

---

## 3. Overview Split Workspace, Month-over-Month & Burn-Down Charts

![MileWise Overview Dashboard](../images/01-dashboard-overview.png)

- **Compact Cockpit Strip:** Shows vehicle schedule, utilization semi-arc gauge, **Miles Driven vs. Cap**, **Trailing Pace vs. Budget**, **Projected Maturity Total**, and **Estimated Turn-In Cost** above lightweight sub-tabs (**Pace & MoM Chart**, **Ledger & Trips**, **Buyout & What-If**).
- **Month-over-Month & Cumulative Burn-Down Chart:** Defaults to **Month-over-Month** bars color-coded against your monthly linear budget with a `3-mo` rolling average (`6M`, `12M`, `All + Planned`), plus a one-click switch to **Cumulative Burn-Down** with interactive crosshair scrubbing. Hover or focus any month column to inspect miles driven, monthly budget variance, MoM change, and ending odometer.
- **Persistent Collapsible Copilot:** Keep **Concierge & Approvals** pinned on the right while inspecting charts, ledger entries, or buyout scenarios on the left, or click **Hide Copilot** for full-width analytics.
- **Stale Odometer Alert:** Appears automatically whenever your latest active reading is older than `30 days`.

---

## 4. Uploading a Lease Contract PDF (Ephemeral Parsing)

![Contract Upload and Review Form](../images/02-contract-upload-review.png)

1. Select **Upload Contract** in the top navigation bar.
2. Choose a digital lease agreement PDF (`<= 5 MB`, `<= 25 pages`, unencrypted).
3. Click **Extract Terms (In-Memory)** — MileWise validates magic bytes and page limits, extracts contract fields in memory, and immediately discards raw PDF bytes before writing anything to session state or storage.
4. Review or edit any pre-filled fields (`Vehicle Name`, `Start/End Date`, `Total Miles Allowed`, `Excess Rate`, `Residual Value`, and fees) and click **Confirm & Save Contract**.

> **Try it cleanly:** A synthetic test agreement is included at `samples/synthetic_lease_contract.pdf`.

---

## 5. Logging Odometer Checkpoints & Auditing History

![Odometer Ledger and Void Modal](../images/03-odometer-ledger-void.png)

- **Normal Check-In:** Click **Log Odometer**, enter miles, date, and optional note, then save.
- **Anomaly Guards:** MileWise checks every submission atomically for:
  - `backwards_reading` *(lower than contract start or prior reading)*
  - `daily_spike` *(`> 300 miles/day`)*
  - `pace_outlier_3x` *(`> 3x` trailing historical pace across 3+ readings)*
  - `adjacent_digit_transposition` *(e.g. `18,420` instead of `14,820`)*
- **Filter & Sort:** Filter ledger rows by **All**, **Active**, **Anomalous**, or **Voided**, and click any column header (`Date`, `Odometer`, `Delta`, `Pace`) to sort.
- **Void / Correct:** Entries are never silently deleted. Click **Void / Correct**, provide an audit reason, and optionally enter the corrected odometer reading to keep full traceability.

---

## 6. Concierge Chat, HITL Confirmations & Lease-End Matrix

![Concierge Chat and HITL Confirmation Card](../images/04-concierge-hitl-approval.png)

- **Ask Questions Safely:** Ask *"Compare turn-in vs buyout"* or *"How much will a 600 mile trip cost?"* — `LedgerService` runs deterministic math and shows explicit Turn-In, Pre-Buy, and Lease Buyout comparisons with informational disclaimers.
- **HITL Action Cards:** Whenever the concierge proposes saving a contract, logging an anomalous reading, voiding an entry, or adding a planned trip, execution pauses cleanly and displays an **Approve / Reject** confirmation card with exact locked arguments.
- **Approval Expiry:** An unanswered card expires after `10` further chat messages or `24 hours`, whichever comes first. Each card shows how many messages and how much time it has left. Approving an expired card returns `409`; ask the concierge again to get a fresh card.
- **Sending Several Messages:** You can keep typing while the concierge is working. The status line shows the **Active** request and any **Queued** ones, and they are answered in order within the same conversation.
- **Memory Across Chats:** The concierge remembers driving habits you mention (for example, *"I drive to Tahoe most weekends"*) and can recall them in later conversations.
  - Only what you typed is remembered, after PII scrubbing. Concierge replies are not stored.
  - Remembered habits are advisory. They never change your projection unless you add a planned trip and approve it.
  - Mileage and cost figures are never recalled from memory. The concierge reruns the calculator on every turn that quotes one, so a follow-up question may trigger a fresh calculation.
  - Memory needs a configured memory backend (Vertex AI Memory Bank on Google Cloud). Local development keeps it in process memory only, so it resets on restart.
- **PII Protection:** Driver license numbers, VINs, emails, and phone numbers pasted into chat are scrubbed automatically before session persistence or memory indexing.

---

## 7. Responsive Layout & Troubleshooting

![MileWise Responsive Mobile Layout](../images/05-user-guide-mobile.png)

### Common Troubleshooting

| Symptom | Likely Cause | Resolution |
| --- | --- | --- |
| **HTTP `401 Authentication required`** | Missing or expired signed session cookie | Click **Sign In** again; verify `MILEWISE_SESSION_SECRET` stayed constant across restarts |
| **HTTP `403 Origin rejected by CSRF policy`** | `PUBLIC_BASE_URL` mismatches browser URL | Set `PUBLIC_BASE_URL` to match the exact scheme + host users visit |
| **HTTP `413` or `400` on PDF upload** | File exceeds `5 MB`, exceeds `25 pages`, is encrypted, or lacks `%PDF-` header | Export an unencrypted PDF under size/page limits or enter contract terms manually |
| **HTTP `409 Confirmation request has expired or was already resolved`** | HITL card expired (`10` messages or `24 hours`) or was already approved/rejected in another tab | Refresh the dashboard, then ask the concierge again if you still want the action |
| **Reply says the calculator must run first** | A reply tried to quote a mileage or cost figure without a calculation in that turn | Ask the concierge to calculate your projection or comparison again |
| **HTTP `422 Message is empty after removing reserved markup`** | The message contained only reserved `<PAST_CONVERSATIONS>` markup | Rephrase the message in plain text |

---

## 8. Mobile PWA Install & Camera Odometer Scan (`v0.2.0`)

- **Install to Home Screen (PWA):** Open MileWise on mobile Safari/Chrome and choose **Add to Home Screen** (or **Install App**). The static-only service worker (`/sw.js`) caches UI stylesheets/scripts while never caching authenticated `/api/*` or `/auth/*` responses.
- **Ephemeral Odometer Photo Capture:** In **Quick Log & What-If Workbench**, click **Scan Photo**, take a crisp picture of your total vehicle odometer display (`JPEG`/`PNG`/`WebP`/`HEIC`, `<= 8 MB`), wait for Gemini vision extraction to pre-fill **Odometer (mi)** (converting km with an explicit warning when needed), verify the number, and click **Check In**. Raw image bytes are discarded immediately after parsing.
- **Using on Your Phone Away from Desktop (`public` profile):** Restricted corporate orgs require the workstation IAP tunnel, whereas deploying MileWise to a personal Google Cloud project with `deploy_profile = "public"`, `auth_mode = "google_oauth"`, and `allowed_emails = "you@gmail.com"` exposes the HTTPS Cloud Run URL directly to your authenticated phone browser.
