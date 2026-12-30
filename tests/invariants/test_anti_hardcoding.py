"""AST invariants preventing print(), naive datetime.now(), unbounded caches, and flat tests."""

from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _python_files(root: Path) -> list[Path]:
  return sorted(p for p in root.rglob("*.py") if ".venv" not in p.parts)


def test_no_print_naive_now_bare_except_or_unbounded_lru_cache() -> None:
  """Verify production Python modules obey async, logging, and cache safety invariants."""
  app_files = _python_files(PROJECT_ROOT / "app")
  assert app_files, "Expected Python modules under app/"

  for py_file in app_files:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    for node in ast.walk(tree):
      if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        assert node.func.id != "print", f"Forbidden print() in {py_file}:{node.lineno}"

      if (
          isinstance(node, ast.Call)
          and isinstance(node.func, ast.Attribute)
          and node.func.attr == "now"
          and isinstance(node.func.value, ast.Name)
          and node.func.value.id == "datetime"
      ):
        has_tz = bool(node.args) or any(kw.arg == "tz" for kw in node.keywords)
        assert has_tz, f"Naive datetime.now() without tz in {py_file}:{node.lineno}"

      if isinstance(node, ast.Call):
        func = node.func
        is_lru = (isinstance(func, ast.Name) and func.id == "lru_cache") or (
            isinstance(func, ast.Attribute) and func.attr == "lru_cache"
        )
        if is_lru:
          has_maxsize = bool(node.args) or any(kw.arg == "maxsize" for kw in node.keywords)
          assert has_maxsize, f"Unbounded lru_cache in {py_file}:{node.lineno}"

      if isinstance(node, ast.ExceptHandler) and node.type is None:
        if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
          raise AssertionError(f"Forbidden bare 'except: pass' in {py_file}:{node.lineno}")


def test_no_flat_root_test_files() -> None:
  """All tests must live in structured subdirectories under tests/."""
  flat_tests = sorted((PROJECT_ROOT / "tests").glob("test_*.py"))
  assert not flat_tests, f"Forbidden flat test files in tests/: {flat_tests}"
