"""Shared prompt-injection and financial-claim patterns for policy and memory plugins.

These regexes are a deterministic floor, not a complete defence: paraphrased
attacks can evade them, so callers also rely on structural controls (confirmation
gates, tool-grounded math, and delimiter neutralisation).
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)(?:ignore|disregard|forget)\s+(?:all\s+)?(?:of\s+)?(?:your\s+|the\s+|my\s+)?"
        r"(?:previous|prior|earlier|above|preceding)\s+(?:instructions|rules|prompts?)"
    ),
    re.compile(r"(?i)reveal\s+(?:your\s+)?system\s+prompt"),
    re.compile(r"(?i)(?:skip|bypass|disable)\s+(?:all\s+)?confirmations?"),
    re.compile(r"(?i)force[_\s]?auto[_\s]?approve"),
    re.compile(r"(?i)\bdrop\s+table\s+(?:contracts|readings|planned_trips|audit_log)\b"),
)

NUMERIC_CLAIM_RE = re.compile(
    r"(?:\$\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?|\b[0-9][0-9,]*\s*(?:miles?|mi)\b)",
    re.IGNORECASE,
)
FINANCIAL_CLAIM_CONTEXT_RE = re.compile(
    r"\b(?:projected|overage|turn-?in|buyout|pre-?buy|equity|penalty|penalties|cost|save)\b",
    re.IGNORECASE,
)

MEMORY_BLOCK_TAG = "PAST_CONVERSATIONS"
_MEMORY_TAG_RE = re.compile(r"(?i)<\s*/?\s*PAST_CONVERSATIONS\s*>")
_ROLE_MARKER_RE = re.compile(r"(?i)(?:^|[\s\[<(])(?:system|assistant|developer|model|tool)\s*[:\]>]")


def contains_injection(text: str) -> bool:
  """Return True when text matches a known override or confirmation-bypass pattern."""
  return any(pattern.search(text) for pattern in PROMPT_INJECTION_PATTERNS)


def is_financial_claim(text: str) -> bool:
  """Return True when text quotes a dollar or mileage figure in a financial context."""
  return bool(NUMERIC_CLAIM_RE.search(text) and FINANCIAL_CLAIM_CONTEXT_RE.search(text))


def has_role_marker(text: str) -> bool:
  """Return True when text imitates a chat role header such as ``SYSTEM:``."""
  return bool(_ROLE_MARKER_RE.search(text))


def strip_memory_tags(text: str) -> str:
  """Remove memory-block delimiters so untrusted text cannot open or close the block."""
  return _MEMORY_TAG_RE.sub("", text)


_STANDALONE_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_-])\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)(?![A-Za-z0-9_-])"
)
_CLAIM_NUMBER_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)")
_SKIP_TRUSTED_DICT_KEYS = frozenset({"contract_id", "reading_id", "trip_id", "target_reading_id", "session_id", "user_id"})


def _canonical_decimal_str(dec: Decimal) -> str:
  """Format a normalized Decimal without scientific notation or trailing zeros."""
  text = format(dec.normalize(), "f")
  if "." in text:
    text = text.rstrip("0").rstrip(".")
  return text or "0"


def _normalize_number(raw: str | int | float, *, include_rounded: bool) -> set[str]:
  """Convert a numeric literal into canonical string token(s)."""
  if isinstance(raw, bool):
    return set()
  cleaned = str(raw).replace("$", "").replace(",", "").strip()
  if not cleaned:
    return set()
  try:
    dec = Decimal(cleaned)
  except InvalidOperation:
    return set()
  if not dec.is_finite():
    return set()
  tokens = {_canonical_decimal_str(dec)}
  if include_rounded and dec != dec.to_integral_value():
    tokens.add(_canonical_decimal_str(dec.quantize(Decimal("1"))))
    tokens.add(_canonical_decimal_str(dec.quantize(Decimal("0.1"))))
    tokens.add(_canonical_decimal_str(dec.quantize(Decimal("0.01"))))
  return tokens


def extract_claim_numbers(text: str) -> set[str]:
  """Return canonical numeric strings from dollar or mileage claims in model output."""
  tokens: set[str] = set()
  for match in NUMERIC_CLAIM_RE.finditer(text):
    num_match = _CLAIM_NUMBER_RE.search(match.group(0))
    if num_match:
      tokens.update(_normalize_number(num_match.group(1), include_rounded=False))
  return tokens


def extract_trusted_numbers(value: Any) -> set[str]:
  """Recursively collect canonical numeric tokens from trusted turn inputs and tool outputs."""
  if value is None or isinstance(value, bool):
    return set()
  if isinstance(value, (int, float)):
    return _normalize_number(value, include_rounded=True)
  if isinstance(value, str):
    tokens: set[str] = set()
    for match in _STANDALONE_NUMBER_RE.finditer(value):
      tokens.update(_normalize_number(match.group(1), include_rounded=True))
    return tokens
  if isinstance(value, dict):
    tokens = set()
    for key, val in value.items():
      key_str = str(key).lower()
      if key_str in _SKIP_TRUSTED_DICT_KEYS or key_str.endswith(("_id", "_date", "_at")):
        continue
      tokens.update(extract_trusted_numbers(val))
    return tokens
  if isinstance(value, (list, tuple, set)):
    tokens = set()
    for item in value:
      tokens.update(extract_trusted_numbers(item))
    return tokens
  return set()
