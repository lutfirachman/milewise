"""Invariant test asserting Google-style docstrings across all 11 ADK tools."""

from __future__ import annotations

import inspect

from app.storage.service import LedgerService
from app.storage.sqlite_repo import SqliteLedgerRepository
from app.tools.lease_tools import ALL_TOOL_NAMES, build_lease_tools


async def test_all_tools_have_complete_google_docstrings(tmp_path) -> None:
  """Every tool function must document purpose, every parameter, and Returns:."""
  repo = SqliteLedgerRepository(tmp_path / "doc_check.db")
  await repo.init()
  try:
    bundle = build_lease_tools(LedgerService(repo))
  finally:
    await repo.close()

  assert tuple(bundle.raw_functions.keys()) == ALL_TOOL_NAMES
  assert len(ALL_TOOL_NAMES) == 11

  for name, fn in bundle.raw_functions.items():
    doc = inspect.getdoc(fn) or ""
    assert len(doc) >= 40, f"Tool '{name}' docstring is missing or too short."
    assert "Args:" in doc, f"Tool '{name}' docstring missing 'Args:' section."
    assert "Returns:" in doc, f"Tool '{name}' docstring missing 'Returns:' section."
    for param_name in inspect.signature(fn).parameters:
      assert (
          f"{param_name}:" in doc
      ), f"Tool '{name}' docstring missing parameter entry '{param_name}:'."
