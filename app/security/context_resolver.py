"""Explicit-map template placeholder resolution preventing ambient env leakage."""

from __future__ import annotations

import re
from collections.abc import Mapping

_PLACEHOLDER_RE = re.compile(r"\[\[([A-Z0-9_]+)\]\]")


def resolve_context(
    template: str,
    variables: Mapping[str, str],
    *,
    strict: bool = True,
) -> str:
  """Substitute ``[[VARIABLE_NAME]]`` tokens strictly from an explicit mapping.

  Never reads ``os.environ``, so ambient process secrets cannot leak into prompts.

  Args:
    template: Input text possibly containing ``[[VARIABLE_NAME]]`` placeholders.
    variables: Explicit allowlisted mapping of placeholder keys to string values.
    strict: When True, raise ``KeyError`` if an unknown placeholder is encountered.

  Returns:
    Rendered string with known placeholders replaced cleanly.
  """

  def _replace(match: re.Match[str]) -> str:
    key = match.group(1)
    if key in variables:
      return str(variables[key])
    if strict:
      raise KeyError(f"Unallowlisted context variable placeholder: {key}")
    return f"[UNRESOLVED:{key}]"

  return _PLACEHOLDER_RE.sub(_replace, template)
