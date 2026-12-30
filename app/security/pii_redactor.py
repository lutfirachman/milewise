"""Linear-time PII scrubber for telemetry, session ingestion, and memory writes."""

from __future__ import annotations

import re
from typing import Any

# Linear-time patterns avoiding nested quantifiers to prevent ReDoS on large inputs.
_VIN_RE = re.compile(r"\b(?=[A-HJ-NPR-Z0-9]{17}\b)(?=[A-HJ-NPR-Z]*[0-9])(?=[0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_DL_RE = re.compile(r"(?i)\b(?:DL|Driver(?:'s)?\s+License)\s*(?:#|No\.?|Number)?\s*:?\s*[A-Z0-9-]{6,15}\b")
_ACCT_RE = re.compile(
    r"(?i)\b(?:Acct|Account)[ \t]*(?:#|No\.?|Number)?[ \t]*:?[ \t]*"
    r"(?=[A-Z0-9-]{6,20}\b)(?=(?:[A-Z-]*\d){4})[A-Z0-9-]{6,20}\b"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,120}\.[A-Za-z]{2,12}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")
_STREET_SUFFIXES = (
    "St|Street|Ave|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Way|Ct|Court|Pl|Place|Pkwy|Parkway|Cir|Circle"
)
_ADDRESS_RE = re.compile(
    rf"\b\d{{1,6}}\s+(?:[A-Za-z0-9.-]{{1,24}}\s+){{1,4}}(?:{_STREET_SUFFIXES})\b\.?",
    re.IGNORECASE,
)

_MAX_SCRUB_DEPTH = 16


class PiiRedactor:
  """Masks common personal identifiers across text, structured payloads, and exceptions."""

  @staticmethod
  def scrub_text(text: str) -> str:
    """Replace sensitive personal identifiers in text with fixed redaction tokens."""
    if not text:
      return text
    out = _VIN_RE.sub("[REDACTED_VIN]", text)
    out = _SSN_RE.sub("[REDACTED_SSN]", out)
    out = _DL_RE.sub("[REDACTED_DL]", out)
    out = _ACCT_RE.sub("[REDACTED_ACCOUNT]", out)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _PHONE_RE.sub("[REDACTED_PHONE]", out)
    out = _ADDRESS_RE.sub("[REDACTED_ADDRESS]", out)
    return out

  @classmethod
  def scrub_value(cls, value: Any, _depth: int = 0) -> Any:
    """Recursively scrub strings inside dicts, lists, and tuples safely."""
    if _depth >= _MAX_SCRUB_DEPTH:
      return "[REDACTED_MAX_DEPTH]"
    if isinstance(value, str):
      return cls.scrub_text(value)
    if isinstance(value, dict):
      return {str(k): cls.scrub_value(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, list):
      return [cls.scrub_value(item, _depth + 1) for item in value]
    if isinstance(value, tuple):
      return tuple(cls.scrub_value(item, _depth + 1) for item in value)
    return value

  @classmethod
  def scrub_dict(cls, payload: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-copied dictionary with all string values scrubbed."""
    scrubbed = cls.scrub_value(payload, 0)
    return scrubbed if isinstance(scrubbed, dict) else {}

  @classmethod
  def scrub_exception(cls, exc: BaseException) -> str:
    """Return exception class name and PII-scrubbed message without tracebacks."""
    return f"{type(exc).__name__}: {cls.scrub_text(str(exc))}"
