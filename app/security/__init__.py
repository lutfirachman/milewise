"""Security utilities: auth, PII redaction, context resolution, PDF validation."""

from .auth import (
    AuthenticatedUser,
    clear_session_cookie,
    is_email_authorized,
    require_authenticated_user,
    set_session_cookie,
    sign_session_cookie,
    verify_origin_or_referer,
    verify_session_cookie,
)
from .context_resolver import resolve_context
from .image_validator import ImageValidationResult, validate_image_bytes
from .pdf_validator import PdfValidationResult, validate_pdf_bytes
from .pii_redactor import PiiRedactor

__all__ = [
    "AuthenticatedUser",
    "ImageValidationResult",
    "PdfValidationResult",
    "PiiRedactor",
    "clear_session_cookie",
    "is_email_authorized",
    "require_authenticated_user",
    "resolve_context",
    "set_session_cookie",
    "sign_session_cookie",
    "validate_image_bytes",
    "validate_pdf_bytes",
    "verify_origin_or_referer",
    "verify_session_cookie",
]
