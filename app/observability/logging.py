"""PII-scrubbed single-line JSON structured logging."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace

from app.security.pii_redactor import PiiRedactor


def hash_user_id(user_id: str) -> str:
  """Return a stable 12-char SHA-256 digest of user_id for log correlation."""
  if not user_id:
    return "anon"
  return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:12]


def _current_trace_fields() -> tuple[str, str]:
  """Read active OTel trace_id and span_id in hex when recording."""
  span = trace.get_current_span()
  ctx = span.get_span_context()
  if ctx.is_valid:
    return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
  return "", ""


class JsonLogFormatter(logging.Formatter):
  """Format LogRecord instances as single-line PII-scrubbed JSON objects."""

  def format(self, record: logging.LogRecord) -> str:
    trace_id, span_id = _current_trace_fields()
    payload: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "level": record.levelname,
        "logger": record.name,
        "event_type": getattr(record, "event_type", "log"),
        "trace_id": getattr(record, "trace_id", "") or trace_id,
        "span_id": getattr(record, "span_id", "") or span_id,
        "session_id": getattr(record, "session_id", ""),
        "user_id_hash": getattr(record, "user_id_hash", ""),
        "message": PiiRedactor.scrub_text(record.getMessage()),
        "details": PiiRedactor.scrub_dict(dict(getattr(record, "details", {}) or {})),
    }
    if record.exc_info and record.exc_info[1] is not None:
      payload["error"] = PiiRedactor.scrub_exception(record.exc_info[1])
    return json.dumps(payload, default=str, ensure_ascii=False)


def configure_json_logging(
    *,
    logger_name: str = "milewise",
    level: int = logging.INFO,
) -> logging.Logger:
  """Attach JsonLogFormatter idempotently to the named MileWise logger."""
  logger = logging.getLogger(logger_name)
  logger.setLevel(level)
  if not any(isinstance(getattr(h, "formatter", None), JsonLogFormatter) for h in logger.handlers):
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    logger.addHandler(handler)
  return logger


def emit_structured_event(
    logger: logging.Logger,
    *,
    level: int = logging.INFO,
    event_type: str,
    message: str,
    user_id: str = "",
    session_id: str = "",
    details: dict[str, Any] | None = None,
) -> None:
  """Emit a structured JSON log event with automatic user hashing and PII redaction."""
  logger.log(
      level,
      PiiRedactor.scrub_text(message),
      extra={
          "event_type": event_type,
          "user_id_hash": hash_user_id(user_id) if user_id else "",
          "session_id": session_id,
          "details": PiiRedactor.scrub_dict(details or {}),
      },
  )
