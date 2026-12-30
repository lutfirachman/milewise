"""In-memory PDF upload validator with strict size, header, and page limits."""

from __future__ import annotations

import io
from dataclasses import dataclass

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.models.schemas import InvalidPdfError, PayloadTooLargeError

DEFAULT_MAX_PDF_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_PDF_PAGES = 25


@dataclass(frozen=True, slots=True)
class PdfValidationResult:
  """Validated in-memory PDF metadata and extracted plain text."""

  page_count: int
  byte_size: int
  extracted_text: str


def validate_pdf_bytes(
    raw_bytes: bytes,
    *,
    max_bytes: int = DEFAULT_MAX_PDF_BYTES,
    max_pages: int = DEFAULT_MAX_PDF_PAGES,
) -> PdfValidationResult:
  """Validate PDF upload size, magic bytes, encryption, and page ceiling in memory.

  Never writes uploaded bytes to disk.
  """
  if not raw_bytes:
    raise InvalidPdfError("Uploaded file is empty.")
  if len(raw_bytes) > max_bytes:
    raise PayloadTooLargeError(
        f"Uploaded PDF ({len(raw_bytes)} bytes) exceeds max allowed size ({max_bytes} bytes)."
    )
  if not raw_bytes.startswith(b"%PDF-"):
    raise InvalidPdfError("Uploaded file is not a valid PDF (%PDF- header missing).")

  try:
    reader = PdfReader(io.BytesIO(raw_bytes), strict=False)
  except (PdfReadError, ValueError, OSError) as exc:
    raise InvalidPdfError("Uploaded PDF could not be parsed.") from exc

  if reader.is_encrypted:
    raise InvalidPdfError("Encrypted or password-protected PDFs are not supported.")

  page_count = len(reader.pages)
  if page_count <= 0:
    raise InvalidPdfError("Uploaded PDF contains no pages.")
  if page_count > max_pages:
    raise InvalidPdfError(
        f"Uploaded PDF has {page_count} pages, exceeding maximum allowed ({max_pages} pages)."
    )

  pages_text: list[str] = []
  for page in reader.pages:
    text = page.extract_text() or ""
    if text.strip():
      pages_text.append(text.strip())

  return PdfValidationResult(
      page_count=page_count,
      byte_size=len(raw_bytes),
      extracted_text="\n\n".join(pages_text),
  )
