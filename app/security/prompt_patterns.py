"""Shared prompt-injection and financial-claim patterns for policy and memory plugins.

These regexes are a deterministic floor, not a complete defence: paraphrased
attacks can evade them, so callers also rely on structural controls (confirmation
gates, tool-grounded math, and delimiter neutralisation).
"""

from __future__ import annotations

import re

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
