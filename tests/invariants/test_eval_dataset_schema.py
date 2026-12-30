"""Schema invariant tests for ADK EvalSet and EvalConfig files."""

from __future__ import annotations

from pathlib import Path

from google.adk.evaluation.eval_config import EvalConfig
from google.adk.evaluation.eval_set import EvalSet

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def test_eval_set_and_eval_config_validate_cleanly() -> None:
  """Ensure golden datasets and eval configs parse cleanly under ADK 2.17.1 schemas."""
  eval_set_path = PROJECT_ROOT / "evals" / "golden_dataset.evalset.json"
  eval_cfg_path = PROJECT_ROOT / "evals" / "eval_config.json"
  hitl_set_path = PROJECT_ROOT / "evals" / "hitl_trajectory.evalset.json"
  hitl_cfg_path = PROJECT_ROOT / "evals" / "hitl_eval_config.json"

  parsed_set = EvalSet.model_validate_json(eval_set_path.read_text(encoding="utf-8"))
  parsed_cfg = EvalConfig.model_validate_json(eval_cfg_path.read_text(encoding="utf-8"))
  parsed_hitl = EvalSet.model_validate_json(hitl_set_path.read_text(encoding="utf-8"))
  parsed_hitl_cfg = EvalConfig.model_validate_json(hitl_cfg_path.read_text(encoding="utf-8"))

  assert len(parsed_set.eval_cases) == 5
  assert len(parsed_hitl.eval_cases) == 1
  assert "tool_trajectory_avg_score" in parsed_cfg.criteria
  assert "tool_trajectory_avg_score" in parsed_hitl_cfg.criteria
