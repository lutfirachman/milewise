"""Security tests for fail-closed config, PDF limits, HITL signatures, and context resolver."""

from __future__ import annotations

import inspect
import io
import os

import pytest
from fpdf import FPDF
from pydantic import ValidationError

from app.config import Settings
from app.models.schemas import InvalidPdfError, PayloadTooLargeError
from app.security.context_resolver import resolve_context
from app.security.pdf_validator import validate_pdf_bytes
from app.storage.service import LedgerService
from app.tools.lease_tools import CONFIRMATION_GATED_TOOLS, build_lease_tools


def test_settings_fail_closed_in_production() -> None:
  """Production environment rejects dev_local auth and missing session secret."""
  with pytest.raises(ValidationError, match="AUTH_MODE"):
    Settings(
        _env_file=None,
        app_env="production",
        auth_mode="dev_local",
        milewise_session_secret="a-strong-32-char-session-secret!",
    )

  with pytest.raises(ValidationError, match="MILEWISE_SESSION_SECRET"):
    Settings(
        _env_file=None,
        app_env="production",
        auth_mode="google_oauth",
        milewise_session_secret="too-short",
    )

  prod = Settings(
      _env_file=None,
      app_env="production",
      auth_mode="google_oauth",
      milewise_session_secret="a-strong-32-char-session-secret!",
  )
  assert prod.auth_mode == "google_oauth"


def test_pdf_validator_blocks_oversize_fake_magic_and_page_overflow() -> None:
  """Enforce 5 MB cap, %PDF- magic header, non-empty payload, and 25-page ceiling."""
  with pytest.raises(InvalidPdfError):
    validate_pdf_bytes(b"")

  with pytest.raises(InvalidPdfError):
    validate_pdf_bytes(b"MZ_NOT_A_PDF_EXECUTABLE")

  with pytest.raises(PayloadTooLargeError):
    validate_pdf_bytes(b"%PDF-1.4\n" + (b"0" * (5 * 1024 * 1024 + 64)))

  # 26-page valid PDF must be rejected by default 25-page limit
  pdf = FPDF()
  for idx in range(26):
    pdf.add_page()
    pdf.set_font("Helvetica", size=10)
    pdf.cell(0, 8, f"Synthetic page {idx + 1}")
  over_page_bytes = bytes(io.BytesIO(bytes(pdf.output())).getvalue())
  with pytest.raises(InvalidPdfError, match="26 pages"):
    validate_pdf_bytes(over_page_bytes)


async def test_write_tools_expose_zero_llm_confirmation_bypass_flags(
    ledger_service: LedgerService,
) -> None:
  """No tool exposes approved/confirm_anomaly/skip_confirmation parameters to the LLM."""
  bundle = build_lease_tools(ledger_service, default_user_id="user_a")
  forbidden_params = {
      "approved",
      "approve",
      "confirm",
      "confirmed",
      "confirm_anomaly",
      "allow_anomaly",
      "skip_confirmation",
      "bypass",
  }
  for name, fn in bundle.raw_functions.items():
    params = set(inspect.signature(fn).parameters.keys())
    overlap = params & forbidden_params
    assert not overlap, f"Tool '{name}' exposes bypassable confirmation arg(s): {overlap}"

  # Confirm gated FunctionTools carry require_confirmation or internal request_confirmation
  tool_map = {t.name: t for t in bundle.adk_tools}
  assert {"save_lease_contract", "void_or_correct_odometer_reading", "add_planned_trip"} <= set(
      CONFIRMATION_GATED_TOOLS
  )
  for gated in ("save_lease_contract", "add_planned_trip"):
    assert getattr(tool_map[gated], "_require_confirmation", False) is True

  # void_or_correct_odometer_reading pre-validates target before pausing via request_confirmation
  invalid_void = await bundle.raw_functions["void_or_correct_odometer_reading"](
      "missing_contract", "latest", "Correction test"
  )
  assert invalid_void["status"] == "error"


def test_resolve_context_never_reads_process_environ(monkeypatch: pytest.MonkeyPatch) -> None:
  """Placeholder resolver ignores ambient os.environ and raises on unallowlisted keys."""
  monkeypatch.setenv("MILEWISE_TEST_SECRET", "super-secret-value")
  assert "MILEWISE_TEST_SECRET" in os.environ

  with pytest.raises(KeyError, match="MILEWISE_TEST_SECRET"):
    resolve_context("Leak test [[MILEWISE_TEST_SECRET]]", {"SAFE_VAR": "ok"})
