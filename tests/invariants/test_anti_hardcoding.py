"""AST invariants preventing print(), naive datetime.now(), unbounded caches, and flat tests."""

from __future__ import annotations

import ast
from html.parser import HTMLParser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class _DashboardHtmlInspector(HTMLParser):
  """Collects non-empty <input value=...> defaults and preview metric span text."""

  def __init__(self) -> None:
    super().__init__()
    self.input_values: list[tuple[str, str]] = []
    self._capture_id: str | None = None
    self.element_texts: dict[str, str] = {}

  def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
    attr_map = dict(attrs)
    if tag == "input":
      val = (attr_map.get("value") or "").strip()
      if val:
        self.input_values.append((attr_map.get("id") or "<unnamed>", val))
    elem_id = attr_map.get("id")
    if elem_id in {"preview-annual-rate", "preview-daily-rate"}:
      self._capture_id = elem_id
      self.element_texts.setdefault(elem_id, "")

  def handle_data(self, data: str) -> None:
    if self._capture_id is not None:
      self.element_texts[self._capture_id] += data

  def handle_endtag(self, tag: str) -> None:
    if self._capture_id is not None and tag in {"strong", "span"}:
      self._capture_id = None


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


def test_no_hardcoded_html_form_values_or_static_preview_metrics() -> None:
  """Ensure dashboard HTML forms and preview spans contain no pre-filled demo numbers."""
  html_path = PROJECT_ROOT / "dashboard" / "static" / "index.html"
  parser = _DashboardHtmlInspector()
  parser.feed(html_path.read_text(encoding="utf-8"))

  allowed_slider_defaults = {"whatif-trip-slider", "whatif-tax-input"}
  forbidden_values = [
      (input_id, val)
      for input_id, val in parser.input_values
      if input_id not in allowed_slider_defaults
  ]
  assert not forbidden_values, (
      f"Found pre-filled <input value=...> defaults in index.html: {forbidden_values}"
  )

  for span_id in ("preview-annual-rate", "preview-daily-rate"):
    text = parser.element_texts.get(span_id, "").strip()
    assert text == "--", (
        f"Expected unpopulated placeholder '--' for #{span_id}, found {text!r}"
    )


def test_no_concrete_domain_anchor_numbers_in_prompts() -> None:
  """Prevent numeric lease example anchors from re-entering LLM prompt templates."""
  prompt_files = _python_files(PROJECT_ROOT / "app" / "prompts")
  assert prompt_files, "Expected prompt modules under app/prompts/"
  banned_anchors = ("Civic", "7,500", "36,000", "20 cents", "$24,000")
  for py_file in prompt_files:
    content = py_file.read_text(encoding="utf-8")
    hits = [anchor for anchor in banned_anchors if anchor in content]
    assert not hits, f"Hardcoded example anchors {hits} found in {py_file}"
