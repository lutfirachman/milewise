"""Strict magic-byte and size validator for ephemeral odometer camera photos."""

from __future__ import annotations

from dataclasses import dataclass

from app.models.schemas import InvalidImageError, PayloadTooLargeError

DEFAULT_MAX_IMAGE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ImageValidationResult:
  """In-memory validation summary for an uploaded odometer photo."""

  mime_type: str
  size_bytes: int


def _detect_mime_type(raw_bytes: bytes) -> str | None:
  if raw_bytes.startswith(b"\xff\xd8\xff"):
    return "image/jpeg"
  if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
    return "image/png"
  if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
    return "image/webp"
  if len(raw_bytes) >= 12 and raw_bytes[4:8] == b"ftyp" and raw_bytes[8:12] in {
      b"heic",
      b"heix",
      b"hevc",
      b"hevx",
      b"mif1",
      b"msf1",
  }:
    return "image/heic"
  return None


def validate_image_bytes(
    raw_bytes: bytes,
    *,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
) -> ImageValidationResult:
  """Validate image payload size and magic bytes strictly in memory."""
  if not raw_bytes:
    raise InvalidImageError("Uploaded image file is empty.")
  if len(raw_bytes) > max_bytes:
    raise PayloadTooLargeError(
        f"Image payload ({len(raw_bytes)} bytes) exceeds {max_bytes}-byte limit."
    )
  mime_type = _detect_mime_type(raw_bytes)
  if mime_type is None:
    raise InvalidImageError(
        "Unsupported or invalid image file. Upload JPEG, PNG, WebP, or HEIC photo bytes."
    )
  return ImageValidationResult(mime_type=mime_type, size_bytes=len(raw_bytes))
