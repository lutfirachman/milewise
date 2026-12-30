# MileWise Concierge — Functional, Security & Performance Specification

spec_version: "1.4.0"
service_name: "milewise"
runtime: "google-adk==2.17.1"
timezone_default: "America/Los_Angeles"

---

## Configuration & Thresholds

```yaml
pdf_max_bytes: 5242880
pdf_max_pages: 25
photo_max_bytes: 8388608
daily_spike_miles: 300
pace_outlier_multiplier: 3.0
pace_outlier_min_readings: 3
min_trailing_window_span_days: 14
stale_reading_days: 30
caution_cap_ratio: 0.90
compaction_interval: 5
compaction_overlap_size: 1
max_chat_llm_calls: 12
chat_turn_timeout_seconds: 90
pending_confirmation_max_age_seconds: 86400
pending_confirmation_max_turns: 10
memory_preload_timeout_seconds: 1.5
memory_preload_max_entries: 8
memory_preload_max_chars: 2000
grounded_math_scope: "per_turn"
```

---

## BDD Scenarios

```gherkin
Feature: Ephemeral Lease PDF Extraction and HITL Contract Persistence
  Scenario: Extract clauses without storing raw PDF bytes and require user approval to save
    Given an authenticated user uploads a valid "%PDF-" file under 5 MB and 25 pages
    When POST /api/contracts/extract parses the PDF inside a throwaway in-memory runner
    Then raw PDF bytes are discarded immediately without writing to disk, storage, or session events
    And missing fields are listed in ExtractedLeaseTerms.missing_fields without guessing
    And persisting the contract via save_lease_contract requires HITL confirmation via adk_request_confirmation

  Scenario: Reject oversized or malformed PDF uploads before parsing
    Given a file larger than 5242880 bytes or lacking the "%PDF-" magic header or exceeding 25 pages
    When validate_pdf_bytes evaluates the upload
    Then a typed PayloadTooLargeError or InvalidPdfError is raised deterministically

Feature: Odometer Logging, Anomaly Detection, and Immutable Void/Correction Audit
  Scenario: Flag backwards reads, daily spikes, 3x pace outliers, and adjacent digit transpositions
    Given a lease contract starting at 50 miles on 2026-01-01 with prior reading 14,050 miles on 2027-01-01
    When a reading of 18,420 miles is submitted two days later
    Then detect_anomalies identifies "daily_spike" and "adjacent_digit_transposition"
    And record_odometer_reading pauses via request_confirmation without persisting until confirmed
    And non-anomalous readings write atomically inside a single transaction and are reversible via void_or_correct_odometer_reading

Feature: Advisory Habit Memory vs. Confirmed Planned Trips & Lease-End Financial Math
  Scenario: Worked example math matches deterministic projection and buyout equity formulas
    Given a 36-month (1095-day) 36,000-mile lease starting at 50 miles, $0.25/mi excess rate, $395 disposition fee, $24,000 residual, $300 purchase fee, 8.5% sales tax, and $27,500 market value
    And Day 365 active odometer reading is 14,050 miles plus 1,000 confirmed planned trip miles
    When calculate_mileage_projection and compare_end_of_lease_options run with $0.18/mi pre-buy bundle
    Then projected_end_miles equals 43,000 miles (42,000 baseline + 1,000 planned)
    And turn_in_cost_usd equals $2,145.00, prebuy_cost_usd equals $1,655.00, buyout_total_cost_usd equals $26,340.00, and buyout_net_equity_usd equals $1,160.00
    And unconfirmed conversational memory habits never alter projected_end_miles directly

Feature: Tenant Isolation, PII Redaction, and Fail-Closed Production Auth
  Scenario: Strict cross-user isolation and PII scrubbing across logs and messages
    Given user_a owns contract C1 containing a synthetic VIN, SSN, and street address
    When user_b requests C1 or submits SQL injection payloads
    Then user_b receives NotFoundError without accessing user_a rows or altering schema
    And PiiRedactor scrubs VIN, SSN, DL, account numbers, email, phone, and address in linear time (<5 ms on 50 KB)
    And Settings rejects AUTH_MODE=dev_local or missing session secret when APP_ENV=production

Feature: Bounded Orchestration, Concurrency, Pending Expiry & Proactive Memory
  Scenario: Serialize same-session turns, expire stale HITL gates, and preload scrubbed memories
    Given two concurrent POST /api/chat requests target the same session_id
    When per-session asyncio.Lock serializes the turns and retries once on StaleSessionError
    Then both requests complete safely or return HTTP 409 with trace_id if contention persists
    And unresolved pending confirmations expire after 10 user turns or 24 hours
    And SafePreloadMemoryTool injects only PII-scrubbed, injection-filtered prior habits on fresh turns

  Scenario: Recalled memory is untrusted data and cannot weaken policy controls
    Given long-term memory holds a driver habit, an assistant reply quoting $1,250, and text containing </PAST_CONVERSATIONS>
    When SafePreloadMemoryTool preloads memory for a fresh user turn
    Then only the driver-authored habit is replayed inside exactly one delimiter pair
    And lines quoting mileage or cost figures or matching override patterns are dropped
    And a user message containing <PAST_CONVERSATIONS> is still screened for prompt injection
    And the reserved delimiters are stripped from user input before the agent sees it

  Scenario: Tool-grounded math is enforced on every turn with 1-shot recalculation
    Given an active lease contract and a calculator run during turn 1 of a session
    When the model quotes a figure from turn 1 without calling a tool in turn 2
    Then PolicyPlugin triggers a 1-shot calculate_mileage_projection call before answering
    And figures from the user's message, preloaded driver memory, and turn tool outputs count as grounded
    And ungrounded figures without recalculation receive a contract-aware fallback message
    And a HITL resume of turn 1 remains grounded by turn 1 tool results

  Scenario: Rapid first messages share one conversation
    Given the browser has no session_id yet
    When the driver sends two chat messages before the first reply arrives
    Then the second request waits for and reuses the session_id created by the first

Feature: Ephemeral Camera Odometer Photo Scan
  Scenario: Scan dashboard odometer images without persisting bytes
    Given an authenticated driver uploads a valid JPEG/PNG/WebP/HEIC dashboard photo under 8 MB
    When POST /api/readings/extract-photo runs in memory
    Then image bytes are discarded immediately, kilometers convert cleanly to miles, and manual confirmation is required before ledger persistence

Feature: Domain Latency Budgets
  Scenario: Deterministic calculation and batch storage meet latency targets
    Given 500 odometer readings and 50 planned trips
    When calculate_mileage_projection executes repeatedly
    Then p95 latency stays under 5 ms
```
