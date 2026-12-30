"""Security tests for PiiRedactor across all identifier categories and ReDoS bounds."""

from __future__ import annotations

import time

from app.security.pii_redactor import PiiRedactor


def test_pii_redactor_scrubs_all_required_identifiers() -> None:
  """All 7 sensitive identifier categories must be replaced in text and nested dicts."""
  raw_vin = "1HGCM82633A004352"
  raw_ssn = "123-45-6789"
  raw_dl = "DL# D99281741"
  raw_acct = "Account # 9988776655"
  raw_email = "alex.driver@example.com"
  raw_phone = "(415) 555-0199"
  raw_addr = "742 Evergreen Terrace Ave."

  sample = (
      f"VIN={raw_vin}; SSN={raw_ssn}; {raw_dl}; {raw_acct}; "
      f"email={raw_email}; phone={raw_phone}; address={raw_addr}"
  )
  scrubbed = PiiRedactor.scrub_text(sample)

  for token in (raw_vin, raw_ssn, "D99281741", "9988776655", raw_email, "555-0199", "742 Evergreen"):
    assert token not in scrubbed

  for expected_mask in (
      "[REDACTED_VIN]",
      "[REDACTED_SSN]",
      "[REDACTED_DL]",
      "[REDACTED_ACCOUNT]",
      "[REDACTED_EMAIL]",
      "[REDACTED_PHONE]",
      "[REDACTED_ADDRESS]",
  ):
    assert expected_mask in scrubbed

  # Non-PII lease math text remains legible
  safe = PiiRedactor.scrub_text("Projected 43,000 miles on 36-month Civic lease ($1,750.00).")
  assert "43,000 miles" in safe
  assert "$1,750.00" in safe


def test_pii_redactor_nested_dict_depth_guard_and_exceptions() -> None:
  """Deeply nested payloads terminate cleanly and exceptions never leak raw PII."""
  deep: dict[str, object] = {"leaf": "1HGCM82633A004352"}
  for _ in range(25):
    deep = {"child": deep}

  scrubbed = PiiRedactor.scrub_dict({"email": "alex@example.com", "nested": deep})
  assert scrubbed["email"] == "[REDACTED_EMAIL]"
  assert "1HGCM82633A004352" not in str(scrubbed)

  exc_msg = PiiRedactor.scrub_exception(ValueError("Failed for alex@example.com SSN 123-45-6789"))
  assert exc_msg.startswith("ValueError:")
  assert "alex@example.com" not in exc_msg
  assert "123-45-6789" not in exc_msg


def test_pii_redactor_does_not_overscrub_account_prose_while_redacting_real_ids() -> None:
  """Prose mentioning 'account' remains intact while true >=4-digit account IDs are scrubbed."""
  positives = (
      "Account #ACCT-987654",
      "Acct: 4455-6677",
      "Account Number 12345678",
  )
  for sample in positives:
    assert PiiRedactor.scrub_text(f"Ref {sample} ok") == "Ref [REDACTED_ACCOUNT] ok"

  negatives = (
      "Contract c_missing was not found in your account.",
      "Contract c_missing was not found in your account records.",
      "Check your account balance and account holder details.",
      "not found in your account\n2027-01-01",
  )
  for prose in negatives:
    assert PiiRedactor.scrub_text(prose) == prose


def test_pii_redactor_resists_redos_adversarial_inputs() -> None:
  """Pathological long repetitive strings scrub in linear time (<50 ms)."""
  adversarial = ("1234 " + "Main " * 5000 + "Account " + "A" * 50000) * 1
  start = time.perf_counter()
  out = PiiRedactor.scrub_text(adversarial)
  elapsed_ms = (time.perf_counter() - start) * 1000.0
  assert len(out) > 0
  assert elapsed_ms < 50.0, f"ReDoS risk: scrub took {elapsed_ms:.2f} ms"
