"""Generic public-repository hygiene checks preventing accidental key/env/path leaks."""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SKIP_DIRS = {".venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".terraform"}
_TEXT_EXTS = {".py", ".md", ".toml", ".yaml", ".yml", ".json", ".html", ".css", ".js", ".tf", ".txt", ".lock"}

_GENERIC_SECRET_AND_INTERNAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("oauth_secret_prefix", re.compile(r"\bGOCSP" + r"X-[0-9A-Za-z_-]{10,}\b")),
    ("github_pat_prefix", re.compile(r"\b(?:gh" + r"p|github_pat)_[0-9A-Za-z_]{20,}\b")),
    ("home_abs_path", re.compile(r"(?:/Users/|/home/|file:///)[A-Za-z0-9._-]+")),
)


def _iter_repo_files() -> list[Path]:
  files: list[Path] = []
  for path in PROJECT_ROOT.rglob("*"):
    if any(part in _SKIP_DIRS for part in path.parts):
      continue
    if path.is_file():
      files.append(path)
  return sorted(files)


def test_no_secret_files_tfstate_or_dotenv_tracked_in_repo() -> None:
  """Repo tree must never contain real .env files, terraform state, or non-PyPI registries."""
  for path in _iter_repo_files():
    name = path.name
    assert not (name == ".env" or (name.startswith(".env.") and name != ".env.example")), (
        f"Forbidden env file in repo: {path}"
    )
    assert ".tfstate" not in name, f"Forbidden terraform state file: {path}"
    assert not (name.endswith(".tfvars") and name != "terraform.tfvars.example"), (
        f"Forbidden tfvars file: {path}"
    )

  lock_path = PROJECT_ROOT / "uv.lock"
  if lock_path.exists():
    registries = set(re.findall(r'registry\s*=\s*"([^"]+)"', lock_path.read_text(encoding="utf-8")))
    assert registries <= {"https://pypi.org/simple"}, (
        f"Unexpected non-PyPI package registry in uv.lock: {registries}"
    )


def test_no_generic_secrets_or_machine_paths_in_text_files() -> None:
  """Text files must not contain private keys, token prefixes, or local home URIs."""
  for path in _iter_repo_files():
    if path.suffix.lower() not in _TEXT_EXTS:
      continue
    if path == Path(__file__).resolve():
      continue
    content = path.read_text(encoding="utf-8", errors="ignore")
    for label, pattern in _GENERIC_SECRET_AND_INTERNAL_PATTERNS:
      match = pattern.search(content)
      assert match is None, f"Hygiene violation ({label}) in {path}: {match.group(0)}"
