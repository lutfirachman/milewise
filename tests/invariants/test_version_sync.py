"""Single-source-of-truth version parity across app, pyproject.toml, and mockup."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from app.version import APP_VERSION

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def test_version_parity_across_manifest_module_and_mockup() -> None:
  """APP_VERSION must match pyproject.toml [project].version and mockup badge."""
  pyproject_data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
  assert pyproject_data["project"]["version"] == APP_VERSION

  mockup_path = PROJECT_ROOT / "dashboard" / "mockups" / "milewise-v1.html"
  if mockup_path.exists():
    html = mockup_path.read_text(encoding="utf-8")
    match = re.search(r'id="env-version-badge"[^>]*>v([^<]+)<', html)
    assert match is not None, "Missing #env-version-badge in mockup HTML"
    assert match.group(1) == APP_VERSION

  spa_index = PROJECT_ROOT / "dashboard" / "static" / "index.html"
  assert spa_index.exists(), "Missing dashboard/static/index.html"
  spa_html = spa_index.read_text(encoding="utf-8")
  assert "v__APP_VERSION__" in spa_html
  assert "?v=__APP_VERSION__" in spa_html
